"""Portable pilot backend: run only on a trusted local machine or behind reviewed HTTPS proxy."""
import argparse, contextlib, csv, datetime, functools, getpass, hashlib, hmac, ipaddress, json, math, os, re, secrets, sqlite3, sys, threading, time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
import integrations

ROOT = Path(__file__).resolve().parent
LIMIT = 8192
SESSION_LIFE = 8 * 3600
ROLES = {"Руководитель компании", "Финансы", "Закупки", "HR", "Договоры / юристы", "Внутренний сервис", "ИТ / цифровизация", "Другое"}
INTEREST = {"Старт", "Стандарт", "Комплекс"}
EMAIL = re.compile(r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
 id INTEGER PRIMARY KEY,
 created INTEGER NOT NULL,
 name TEXT NOT NULL, company TEXT NOT NULL, email TEXT NOT NULL, role TEXT NOT NULL,
 consent_version TEXT NOT NULL, contact_consent INTEGER NOT NULL CHECK(contact_consent=1)
);
CREATE TABLE IF NOT EXISTS sessions (
 digest TEXT PRIMARY KEY, lead_id INTEGER REFERENCES leads(id) ON DELETE CASCADE,
 expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS requests (
 id INTEGER PRIMARY KEY,
 lead_id INTEGER REFERENCES leads(id) ON DELETE CASCADE, created INTEGER NOT NULL,
 interest TEXT NOT NULL, consent_version TEXT NOT NULL,
 consent INTEGER NOT NULL CHECK(consent=1),
 score INTEGER, scenarios TEXT NOT NULL DEFAULT '',
 case_text TEXT NOT NULL DEFAULT '', calc_text TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS touches (
 id INTEGER PRIMARY KEY,
 lead_id INTEGER NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
 day TEXT NOT NULL, channel TEXT NOT NULL, note TEXT NOT NULL, author TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS staff (
 id INTEGER PRIMARY KEY, login TEXT UNIQUE NOT NULL, display TEXT UNIQUE NOT NULL, pw TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS staff_sessions (
 digest TEXT PRIMARY KEY, staff_id INTEGER NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
 expires INTEGER NOT NULL
);
"""
# Поля, добавленные позже: старая база дополняется при запуске
LATER={"leads":[("news","INTEGER NOT NULL DEFAULT 0"),("source","TEXT NOT NULL DEFAULT ''"),("medium","TEXT NOT NULL DEFAULT ''"),("campaign","TEXT NOT NULL DEFAULT ''"),("referrer","TEXT NOT NULL DEFAULT ''"),("phone","TEXT NOT NULL DEFAULT ''"),
 ("stage","TEXT NOT NULL DEFAULT 'new'"),("top","TEXT NOT NULL DEFAULT 'new'"),("owner","TEXT NOT NULL DEFAULT ''"),("next_text","TEXT NOT NULL DEFAULT ''"),("next_date","TEXT NOT NULL DEFAULT ''")],
 "requests":[("timing","TEXT NOT NULL DEFAULT ''"),("comment","TEXT NOT NULL DEFAULT ''"),("answers","TEXT NOT NULL DEFAULT ''")],
 "staff":[("manager","INTEGER NOT NULL DEFAULT 0")]}
STAGES={"new":"Новый контакт","request":"Заявка","contact":"Связались","meeting":"Встреча","offer":"Предложение","deal":"Договор","later":"Отложен","lost":"Отказ"}
MAIN=list(STAGES)[:6]
CHANNELS={"Письмо","Звонок","Сообщение","Встреча"}
TIMING={"","В ближайший месяц","В течение квартала","Позже","Пока изучаем"}
QUESTIONS={"volume","data","platform","owner","measure","rules","shadow","skills","integration","quality"}
BENCH_FROM=30  # сравнение с другими компаниями показываем, когда накопилось столько диагностик
STAFF_LIFE=12*3600
LOGIN_HITS={}
SCENARIOS = {"supplier","rfq","invoice","monthly","expenses","contract","obligation","policy","training","support","memo","kb"}
POST_LIMIT, POST_WINDOW = 20, 600  # запросов с одного адреса за 10 минут
HITS, HITS_LOCK = {}, threading.Lock()
class Problem(Exception):
    def __init__(self,status,reason): self.status,self.reason=status,reason

def init_db(path):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd=os.open(path,os.O_CREAT|os.O_WRONLY,0o600); os.close(fd)
    os.chmod(path,0o600)
    with connect(path) as db:
        db.executescript(SCHEMA);db.executescript(integrations.SCHEMA)
        have={row[1] for row in db.execute("PRAGMA table_info(requests)")}
        if "score" not in have:db.execute("ALTER TABLE requests ADD COLUMN score INTEGER")
        for col in ("case_text","calc_text"):
            if col not in have:db.execute(f"ALTER TABLE requests ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        if "scenarios" not in have:db.execute("ALTER TABLE requests ADD COLUMN scenarios TEXT NOT NULL DEFAULT ''")
        for table,cols in LATER.items():
            have={row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            for col,kind in cols:
                if col not in have:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
                    # заявки из старой базы сразу попадают на свой этап
                    if col=="manager":db.execute("UPDATE staff SET manager=1")  # до разделения прав все видели всё
                    if col=="top":db.execute("UPDATE leads SET stage='request',top='request' WHERE id IN (SELECT lead_id FROM requests)")

@contextlib.contextmanager
def connect(path):
    # sqlite3 сам не закрывает соединение при выходе из with
    db=sqlite3.connect(path,timeout=10)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:yield db
    finally:db.close()

def allowed(ip, now):
    with HITS_LOCK:
        if len(HITS)>10000:
            for key in [k for k,v in HITS.items() if now-v[-1]>=POST_WINDOW]:del HITS[key]
        recent=[t for t in HITS.get(ip,[]) if now-t<POST_WINDOW]
        if len(recent)>=POST_LIMIT:return False
        HITS[ip]=recent+[now]
        return True

def diagnosis(value):
    if value is None:return None,""
    if not isinstance(value,dict):raise Problem(400,"Некорректный итог диагностики.")
    score,ids=value.get("score"),value.get("scenarios")
    if type(score) is not int or not 0<=score<=100 or not isinstance(ids,list) or len(ids)>3 or any(not isinstance(i,str) or i not in SCENARIOS for i in ids):
        raise Problem(400,"Некорректный итог диагностики.")
    return score,", ".join(ids)

def answers(value):
    if value is None:return ""
    if not isinstance(value,dict) or set(value)!=QUESTIONS or any(type(v) is not int or v not in (0,1,2) for v in value.values()):raise Problem(400,"Некорректные ответы диагностики.")
    return json.dumps(value,sort_keys=True)

def readiness(marks):
    """То же правило, что на странице: 10 вопросов с одинаковым весом."""
    return int(sum(json.loads(marks).values())/(len(QUESTIONS)*2)*100+.5)

def bench(db):
    """Медиана по компаниям: у каждой берём последнюю диагностику."""
    rows=sorted(r[0] for r in db.execute("SELECT score FROM requests WHERE id IN (SELECT MAX(r.id) FROM requests r JOIN leads l ON l.id=r.lead_id WHERE r.score IS NOT NULL AND r.answers<>'' GROUP BY lower(l.company))"))
    if len(rows)<BENCH_FROM:return None
    return {"n":len(rows),"median":round((rows[(len(rows)-1)//2]+rows[len(rows)//2])/2)}

def register(db,now,name,company,email,role,news,came,version):
    """Повторная регистрация с той же почтой попадает в прежнюю карточку. Имя и компанию не затираем: почта не подтверждена."""
    old=db.execute("SELECT id,name,company FROM leads WHERE lower(email)=lower(?) ORDER BY id LIMIT 1",(email,)).fetchone()
    if not old:
        return db.execute("INSERT INTO leads(created,name,company,email,role,consent_version,contact_consent,news,source,medium,campaign,referrer,next_text,next_date) VALUES (?,?,?,?,?,?,1,?,?,?,?,?,?,?)",(now,name,company,email,role,version,int(news),*came,"Проверить, нужна ли помощь с доступом",workday(2))).lastrowid
    db.execute("UPDATE leads SET news=MAX(news,?),consent_version=? WHERE id=?",(int(news),version,old[0]))
    today=datetime.date.today().isoformat();note="Открыт доступ ещё раз"+("" if (name,company)==old[1:] else f": {name}, {company}")
    if not db.execute("SELECT 1 FROM touches WHERE lead_id=? AND day=? AND channel='Регистрация' AND note=?",(old[0],today,note)).fetchone():
        db.execute("INSERT INTO touches(lead_id,day,channel,note,author) VALUES(?,?,'Регистрация',?,'')",(old[0],today,note))
    return old[0]

def merge(db):
    """Объединяет карточки с одинаковой почтой, накопленные раньше. Остаётся самая ранняя."""
    n=0
    for email, in db.execute("SELECT lower(email) FROM leads GROUP BY lower(email) HAVING COUNT(*)>1").fetchall():
        rows=db.execute("SELECT id,stage,top,owner,next_text,next_date,phone,news FROM leads WHERE lower(email)=? ORDER BY id",(email,)).fetchall()
        keep=rows[0][0];last=max(rows,key=lambda r:(MAIN.index(r[2]) if r[2] in MAIN else 0,r[0]))
        for r in rows[1:]:
            for table in ("requests","touches","sessions"):db.execute(f"UPDATE {table} SET lead_id=? WHERE lead_id=?",(keep,r[0]))
            db.execute("DELETE FROM leads WHERE id=?",(r[0],));n+=1
        pick=lambda i:next((r[i] for r in [last,*reversed(rows)] if r[i]),"")
        db.execute("UPDATE leads SET stage=?,top=?,owner=?,next_text=?,next_date=?,phone=?,news=? WHERE id=?",(last[1],last[2],pick(3),last[4],last[5],pick(6),max(r[7] for r in rows),keep))
    return n

def optional(body,key,maxlen):
    value=body.get(key,"")
    if not isinstance(value,str):raise Problem(400,"Некорректное поле.")
    return clean(value,maxlen) if value.strip() else ""

def visit(value):
    """Метки ссылки: чужой текст режем и чистим, а не отклоняем вместе с контактом."""
    value=value if isinstance(value,dict) else {}
    return [re.sub(r"[^\w.-]","",value[k])[:60] if isinstance(value.get(k),str) else "" for k in ("source","medium","campaign","referrer")]

def day(value,empty=True):
    if value=="" and empty:return ""
    try:return datetime.date.fromisoformat(value).isoformat()
    except (TypeError,ValueError):raise Problem(400,"Проверьте дату.")

def workday(days):
    d=datetime.date.today()
    while days:
        d+=datetime.timedelta(1);days-=d.weekday()<5
    return d.isoformat()

def pw_hash(password,salt=None):
    salt=salt or secrets.token_hex(16)
    return salt+":"+hashlib.pbkdf2_hmac("sha256",password.encode(),bytes.fromhex(salt),310000).hex()
NO_USER=pw_hash("нет такого сотрудника")

def add_staff(db,login,display,password,manager=False):
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,48}",login) or not 1<=len(display.strip())<=60 or not 12<=len(password)<=256:raise ValueError("Логин: 3–48 латинских букв и цифр. Пароль: от 12 символов.")
    db.execute("INSERT INTO staff(login,display,pw,manager) VALUES(?,?,?,?)",(login,display.strip(),pw_hash(password),int(manager)))

def points(role,has_request,score,timing,calc,case):
    """То же правило, что в разделе «Заявки» (функция points на странице). Меняйте оба места."""
    n=(30 if has_request else 0)+(15 if role in ("Руководитель компании","Финансы") else 5)
    if has_request:
        if score is not None:n+=15 if score>60 else 8 if score>30 else 2
        n+={"В ближайший месяц":20,"В течение квартала":12,"Позже":4}.get(timing,0)+(10 if calc else 0)+(10 if case else 0)
    return min(100,n)

def load_request(db,request_id):
    r=db.execute("SELECT r.id,r.interest,r.score,r.timing,r.case_text,r.calc_text,l.company,l.email,l.role FROM requests r JOIN leads l ON l.id=r.lead_id WHERE r.id=?",(request_id,)).fetchone()
    if not r:return None
    n=points(r[8],True,r[2],r[3],r[5],r[4])
    return {"id":r[0],"interest":r[1],"timing":r[3],"company":r[6],"email":r[7],"points":n,"heat":"горячий" if n>=70 else "тёплый" if n>=40 else "холодный"}

def team_leads(db,who=None,manager=True):
    """Руководитель видит всё, сотрудник свои и неназначенные заявки."""
    out=[]
    for r in db.execute("SELECT id,created,name,company,email,phone,role,news,source,medium,campaign,referrer,stage,top,owner,next_text,next_date FROM leads WHERE ? OR owner IN ('',?) ORDER BY id DESC",(int(manager),who or "")):
        lead=dict(zip(("id","created","name","company","email","phone","role","news"),r))
        lead["created"]=datetime.date.fromtimestamp(r[1]).isoformat();lead["news"]=bool(r[7])
        lead["from"]={k:v for k,v in zip(("source","medium","campaign","referrer"),r[8:12]) if v}
        lead.update(zip(("stage","top","owner","next_text","next_date"),r[12:]))
        asks=db.execute("SELECT interest,score,scenarios,timing,comment,case_text,calc_text,answers FROM requests WHERE lead_id=? ORDER BY id DESC",(r[0],)).fetchall()
        lead["requests"]=len(asks);lead["request"]=None
        if asks:
            q=dict(zip(("interest","score","scenarios","timing","comment","case","calc","answers"),asks[0]))
            q["scenarios"]=[x for x in q["scenarios"].split(", ") if x];q["answers"]=json.loads(q["answers"]) if q["answers"] else None;lead["request"]=q
        lead["touches"]=[dict(zip(("day","channel","note","by"),t)) for t in db.execute("SELECT day,channel,note,author FROM touches WHERE lead_id=? ORDER BY id DESC",(r[0],))]
        out.append(lead)
    return out

def team_action(db,action,body,author,manager=False):
    """Действия сотрудника. Каждое меняет одну карточку и оставляет след в истории."""
    lead_id=body.get("id")
    row=db.execute("SELECT stage,top,owner,next_text FROM leads WHERE id=?",(lead_id,)).fetchone() if type(lead_id) is int else None
    if not row or not (manager or row[2] in ("",author)):raise Problem(404,"Контакт не найден. Обновите страницу.")
    stage,top,owner,next_text=row
    note=lambda channel,text:db.execute("INSERT INTO touches(lead_id,day,channel,note,author) VALUES(?,?,?,?,?)",(lead_id,datetime.date.today().isoformat(),channel,text,author))
    higher=lambda new:new if new in MAIN and MAIN.index(new)>MAIN.index(top) else top
    if action=="lead":
        new=body.get("stage")
        if new not in STAGES:raise Problem(400,"Неизвестный этап.")
        who=optional(body,"owner",60)
        if who and who!=owner and not db.execute("SELECT 1 FROM staff WHERE display=?",(who,)).fetchone():raise Problem(400,"Такого сотрудника нет.")
        db.execute("UPDATE leads SET stage=?,top=?,owner=?,next_text=?,next_date=? WHERE id=?",(new,higher(new),who,optional(body,"next_text",200),day(body.get("next_date","")),lead_id))
        if new!=stage:note("Этап",STAGES[stage]+" → "+STAGES[new])
    elif action=="touch":
        if body.get("channel") not in CHANNELS:raise Problem(400,"Выберите, как связались.")
        note(body["channel"],clean(body.get("note"),500))
        new="contact" if stage=="request" else stage
        db.execute("UPDATE leads SET stage=?,top=?,owner=?,next_text=?,next_date=? WHERE id=?",(new,higher(new),owner or author,"Согласовать дату встречи" if new!=stage else next_text,day(body.get("next_date","")),lead_id))
    elif action=="unsubscribe":
        db.execute("UPDATE leads SET news=0 WHERE id=?",(lead_id,));note("Согласие","Отписан от материалов")
    elif action=="forget":db.execute("DELETE FROM leads WHERE id=?",(lead_id,))
    else:raise Problem(404,"Страница не найдена.")

def letter(db,links,body,author,manager):
    """Проверяет письмо сотрудника клиенту и возвращает адрес. Отправка идёт отдельно, чтобы не держать базу."""
    if not links.staff_mail:raise Problem(403,"Отправка с сайта выключена.")
    lead_id=body.get("id");row=db.execute("SELECT email,owner,news FROM leads WHERE id=?",(lead_id,)).fetchone() if type(lead_id) is int else None
    if not row or not (manager or row[1] in ("",author)):raise Problem(404,"Контакт не найден. Обновите страницу.")
    if body.get("material") is not False and not row[2]:raise Problem(403,"Посетитель не давал согласия на материалы.")
    text=body.get("text")
    if not isinstance(text,str) or not 1<=len(text.strip())<=4000 or any(ord(c)<32 and c not in "\n\r\t" for c in text):raise Problem(400,"Проверьте текст письма.")
    if db.execute("SELECT COUNT(*) FROM touches WHERE lead_id=? AND day=? AND channel='Письмо'",(lead_id,datetime.date.today().isoformat())).fetchone()[0]>=3:raise Problem(429,"Сегодня этому контакту уже отправлено три письма.")
    return row[0],clean(body.get("subject"),150),text.strip()

def load_catalog():
    """Названия и показатели берём из index.html, чтобы список на сервере не расходился с сайтом."""
    html=(ROOT/"index.html").read_text(encoding="utf-8")
    block=html[html.index("const CASES=["):html.index("/* КЕЙСЫ: конец */")]
    cases={}
    for line in block.splitlines():
        if line.startswith("{\"id\""):
            c=json.loads(re.sub(r',"f":p=>.*$',"}",line));cases[c["id"]]=c
    part=html[html.index("const catalog=[")+len("const catalog="):html.index("/* СЦЕНАРИИ: конец */")]
    names={s["id"]:s["name"] for s in json.loads(part.strip().rstrip(";"))}
    if not cases or set(names)!=SCENARIOS:raise RuntimeError("Не удалось прочитать кейсы и сценарии из index.html")
    return cases,names
CASES,SCENARIO_NAMES=load_catalog()

def number(value,low=0,high=1e9):
    if type(value) not in (int,float) or not math.isfinite(value) or not low<=value<=high:raise Problem(400,"Некорректные данные расчёта.")
    return value

def show(value): return f"{round(value,3):,.12g}".replace(","," ").replace(".",",")

def case_text(value):
    """Проверяет кейс и возвращает строку для консультанта: эффект и все значения посетителя."""
    if value is None:return ""
    bad=Problem(400,"Некорректные данные кейса.")
    if not isinstance(value,dict) or not isinstance(value.get("id"),str) or value["id"] not in CASES:raise bad
    case,rows,effect=CASES[value["id"]],value.get("values"),value.get("effect")
    if not isinstance(rows,list) or len(rows)!=len(case["p"]) or not isinstance(effect,list) or len(effect)!=2:raise bad
    lo,hi=(number(x,-1e9) for x in effect)
    parts=[]
    for param,row in zip(case["p"],rows):
        if not isinstance(row,list) or len(row)!=2:raise bad
        a,b=(number(x) for x in row)
        parts.append(f"{param['n']} {show(a) if a==b else show(a)+'–'+show(b)} {param['u']}"+("" if [a,b]==param["v"] else " (изменено)"))
    return f"{case['t']}: {show(lo)}–{show(hi)} млн ₽ в год. "+", ".join(parts)

def calc_text(value):
    """Итог калькулятора сервер считает сам по присланным значениям."""
    if value is None:return ""
    bad=Problem(400,"Некорректные данные расчёта.")
    ops=value.get("ops") if isinstance(value,dict) else None
    if not isinstance(ops,list) or not 1<=len(ops)<=3:raise bad
    hours=cash=0;lines=[]
    for op in ops:
        if not isinstance(op,dict) or not isinstance(op.get("id"),str) or op["id"] not in SCENARIOS or not isinstance(op.get("values"),list) or len(op["values"])!=7:raise bad
        qty,before,after,review,share,rate,money=(number(x) for x in op["values"])
        if share>100 or money>100:raise bad
        h=qty*(before-after-review)/60*share/100;hours+=h;cash+=max(h*rate,0)*money/100-max(-h*rate,0)
        lines.append(f"{SCENARIO_NAMES[op['id']]}: {show(qty)} в месяц, {show(before)} мин. до ИИ, {show(after)} с ИИ, {show(review)} проверка, доля {show(share)}%, ставка {show(rate)} ₽/ч, монетизация {show(money)}%")
    capex,opex,pkg=(number(value.get(k)) for k in ("capex","opex","pkg"))
    return f"Часов в месяц {show(round(hours,1))}, чистый эффект за первый год {show(round(12*(cash-opex)-capex-pkg))} ₽. "+". ".join(lines)+f". Разовые затраты {show(capex)} ₽, поддержка {show(opex)} ₽ в месяц, цена продукта {show(pkg)} ₽"

def clean(value, maxlen):
    if not isinstance(value,str): raise Problem(400,"Некорректное поле.")
    value=value.strip()
    if not value or len(value)>maxlen or any(ord(c)<32 or ord(c)==127 for c in value):
        raise Problem(400,"Некорректное поле.")
    return value

def valid_origin(origin, local):
    p=urlsplit(origin)
    return bool(p.hostname and not p.username and not p.password and not p.query and not p.fragment
                and p.path in ("","/") and ((local and p.scheme=="http" and p.hostname in ("127.0.0.1","localhost")) or p.scheme=="https"))

def digest(token): return hashlib.sha256(token.encode()).hexdigest()

def cookie(value, secure, age, name="ai_funnel"):
    return name+"="+value+"; HttpOnly; SameSite=Strict; Path=/; Max-Age="+str(age)+("; Secure" if secure else "")

def make_handler(config):
    class Handler(BaseHTTPRequestHandler):
        timeout=15
        def log_message(self, fmt, *args):
            # No contact details, IP address or raw request URI in logs.
            return
        def client_ip(self):
            # за своим прокси берём адрес, который дописал он сам: последний в списке
            if config.behind_proxy:
                last=self.headers.get("X-Forwarded-For","").split(",")[-1].strip()
                try:return str(ipaddress.ip_address(last))
                except ValueError:pass
            return self.client_address[0]
        def common(self):
            cap=" "+integrations.CAPTCHA_HOST if config.live and config.links.captcha else ""
            stat=" https://mc.yandex.ru https://mc.yandex.com" if config.live and config.links.metrika else ""
            self.send_header("Content-Security-Policy","default-src 'none'; script-src 'unsafe-inline'"+cap+stat+"; style-src 'unsafe-inline'; connect-src 'self'"+cap+stat+"; img-src 'self' data:"+cap+stat+"; frame-src"+(cap or " 'none'")+"; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("X-Frame-Options","DENY")
            self.send_header("Cache-Control","no-store")
            if config.secure: self.send_header("Strict-Transport-Security","max-age=31536000")
        def respond(self,status,payload,extra_cookie=None):
            data=json.dumps(payload,ensure_ascii=False).encode()
            self.send_response(status)
            self.common()
            self.send_header("Content-Type","application/json; charset=utf-8")
            self.send_header("Content-Length",str(len(data)))
            if extra_cookie:self.send_header("Set-Cookie",extra_cookie)
            self.end_headers(); self.wfile.write(data)
        def json_body(self):
            if self.headers.get("Origin") != config.origin:
                raise Problem(403,"Неверный источник запроса.")
            if self.headers.get("Content-Type","").split(";")[0].strip().lower()!="application/json":
                raise Problem(415,"Требуется JSON.")
            try:length=int(self.headers.get("Content-Length",""))
            except ValueError:raise Problem(400,"Некорректный запрос.")
            if length<1 or length>LIMIT:raise Problem(413,"Запрос слишком большой.")
            try:body=json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeError,ValueError):raise Problem(400,"Некорректный JSON.")
            if not isinstance(body,dict):raise Problem(400,"Некорректный JSON.")
            return body
        def token(self,name="ai_funnel"):
            try:
                c=cookies.SimpleCookie();c.load(self.headers.get("Cookie",""))
                t=c[name].value
                return t if re.fullmatch(r"[A-Za-z0-9_-]{40,70}",t) else None
            except (KeyError,cookies.CookieError):return None
        def get_staff(self,db):
            token=self.token("ai_team")
            if token is None:return None
            row=db.execute("SELECT s.display,s.manager FROM staff_sessions x JOIN staff s ON s.id=x.staff_id WHERE x.digest=? AND x.expires>?",(digest(token),int(time.time()))).fetchone()
            return row
        def team(self,path,now):
            body=self.json_body();action=path.rsplit("/",1)[1]
            if action=="mail":
                with connect(config.db) as db:
                    who=self.get_staff(db)
                    if who is None:raise Problem(401,"Войдите заново.")
                    to,subject,text=letter(db,config.links,body,*who)
                try:integrations.send_mail(config.links,[to],subject,text,auto=False)
                except integrations.Failed as ex:raise Problem(502,"Письмо не отправлено. "+str(ex))
                with connect(config.db) as db:team_action(db,"touch",{"id":body["id"],"channel":"Письмо","note":"Отправлено с сайта: "+subject,"next_date":body.get("next_date","")},*who)
                return self.respond(200,{"ok":True})
            with connect(config.db) as db:
                if action=="login":
                    ip=self.client_ip()
                    with HITS_LOCK:
                        recent=[t for t in LOGIN_HITS.get(ip,[]) if now-t<300]
                        if len(LOGIN_HITS)>10000:LOGIN_HITS.clear()
                        if len(recent)>=10:raise Problem(429,"Слишком много попыток. Повторите через 5 минут.")
                        LOGIN_HITS[ip]=recent+[now]
                    login,password=body.get("login"),body.get("password")
                    if not isinstance(login,str) or not isinstance(password,str) or len(password)>256:raise Problem(400,"Проверьте логин и пароль.")
                    row=db.execute("SELECT id,pw FROM staff WHERE login=?",(login.strip(),)).fetchone();saved=row[1] if row else NO_USER
                    if not hmac.compare_digest(pw_hash(password,saved.split(":")[0]),saved) or not row:raise Problem(401,"Неверный логин или пароль.")
                    with HITS_LOCK:LOGIN_HITS.pop(ip,None)
                    token=secrets.token_urlsafe(32)
                    db.execute("DELETE FROM staff_sessions WHERE expires<=?",(now,))
                    db.execute("INSERT INTO staff_sessions VALUES(?,?,?)",(digest(token),row[0],now+STAFF_LIFE))
                    extra=cookie(token,config.secure,STAFF_LIFE,"ai_team")
                else:
                    who=self.get_staff(db)
                    if who is None:raise Problem(401,"Войдите заново.")
                    extra=None
                    if action=="logout":db.execute("DELETE FROM staff_sessions WHERE digest=?",(digest(self.token("ai_team")),));extra=cookie("",config.secure,0,"ai_team")
                    else:team_action(db,action,body,*who)
            self.respond(200,{"ok":True},extra)
        def get_lead(self,db):
            token=self.token()
            if token is None:return None
            row=db.execute("SELECT lead_id FROM sessions WHERE digest=? AND expires>?",(digest(token),int(time.time()))).fetchone()
            return row[0] if row else None
        def do_GET(self):
            path=urlsplit(self.path).path
            if path=="/":
                html=(ROOT/"index.html").read_bytes()
                self.send_response(200);self.common()
                self.send_header("Content-Type","text/html; charset=utf-8")
                self.send_header("Content-Length",str(len(html)))
                self.end_headers();self.wfile.write(html)
            elif path=="/api/config":
                extra={}
                if config.live:
                    extra["metrika"]=config.links.metrika
                    with connect(config.db) as db:extra["bench"]=bench(db)
                self.respond(200,{**extra,"mode":"live" if config.live else "demo",
                                  "privacy_text":config.privacy_text,"privacy_url":config.privacy_url,"captcha":config.links.captcha_site if config.live else ""})
            elif path=="/api/session":
                with connect(config.db) as db:
                    self.respond(200,{"ok":bool(self.get_lead(db))})
            elif path=="/api/team/leads" and config.live:
                with connect(config.db) as db:
                    who=self.get_staff(db)
                    if who is None:self.respond(401,{"error":"Войдите в систему."})
                    else:self.respond(200,{"me":who[0],"manager":bool(who[1]),"mail":config.links.staff_mail,"staff":[r[0] for r in db.execute("SELECT display FROM staff ORDER BY display")],"leads":team_leads(db,*who),"troubles":integrations.troubles(db)})
            else:self.respond(404,{"error":"Страница не найдена."})
        def do_POST(self):
            try:
                path=urlsplit(self.path).path
                team=path.startswith("/api/team/")
                if not team and path not in ("/api/lead","/api/request","/api/logout"):raise Problem(404,"Страница не найдена.")
                if not config.live:raise Problem(403,"Демонстрационный режим: данные не собираются.")
                now=int(time.time())
                if team:return self.team(path,now)
                if path!="/api/logout" and not allowed(self.client_ip(),now):raise Problem(429,"Слишком много запросов. Повторите через 10 минут.")
                body=self.json_body()
                if path=="/api/lead":
                    if body.get("consent") is not True:raise Problem(400,"Необходимо согласие.")
                    name,company,email,role=clean(body.get("name"),120),clean(body.get("company"),150),clean(body.get("email"),254),clean(body.get("role"),60)
                    if not EMAIL.fullmatch(email) or role not in ROLES:raise Problem(400,"Проверьте email и роль.")
                    if not integrations.human(config.links,body.get("captcha"),self.client_ip()):raise Problem(403,"Подтвердите, что вы не робот, и отправьте форму ещё раз.")
                    token=secrets.token_urlsafe(32)
                    old=self.token()
                    with connect(config.db) as db:
                        db.execute("DELETE FROM sessions WHERE expires<=?",(now,))
                        if old:db.execute("DELETE FROM sessions WHERE digest=?",(digest(old),))
                        lead_id=register(db,now,name,company,email,role,body.get("news") is True,visit(body.get("from")),config.consent_version)
                        db.execute("INSERT INTO sessions VALUES (?,?,?)",(digest(token),lead_id,now+SESSION_LIFE))
                    self.respond(201,{"ok":True},cookie(token,config.secure,SESSION_LIFE))
                elif path=="/api/request":
                    interest=clean(body.get("interest"),60)
                    if body.get("consent") is not True or interest not in INTEREST:raise Problem(400,"Проверьте согласие и направление.")
                    score,scenarios=diagnosis(body.get("diagnosis"))
                    diag=body.get("diagnosis");marks=answers(diag.get("answers")) if isinstance(diag,dict) else ""
                    if marks:score=readiness(marks)  # балл считает сервер
                    timing,phone,comment=body.get("timing",""),optional(body,"phone",30),optional(body,"comment",500)
                    if not isinstance(timing,str) or timing not in TIMING or not re.fullmatch(r"[+\d ()-]*",phone):raise Problem(400,"Проверьте телефон и срок начала.")
                    case,calc=case_text(body.get("case")),calc_text(body.get("calc"))
                    with connect(config.db) as db:
                        lead=self.get_lead(db)
                        if lead is None:raise Problem(401,"Сначала откройте доступ.")
                        made=db.execute("INSERT INTO requests(lead_id,created,interest,consent_version,consent,score,scenarios,case_text,calc_text,timing,comment,answers) VALUES (?,?,?,?,1,?,?,?,?,?,?,?)",(lead,now,interest,config.consent_version,score,scenarios,case,calc,timing,comment,marks)).lastrowid
                        integrations.enqueue(db,config.links,made,now)
                        if phone:db.execute("UPDATE leads SET phone=? WHERE id=?",(phone,lead))
                        # новая заявка возвращает контакт в работу, но не сдвигает назад тех, с кем уже договорились о встрече
                        db.execute("UPDATE leads SET stage='request',next_text='Связаться и предложить время встречи',next_date=?,top=CASE top WHEN 'new' THEN 'request' ELSE top END WHERE id=? AND stage IN ('new','later','lost')",(datetime.date.today().isoformat(),lead))
                    config.wake.set()
                    self.respond(201,{"ok":True})
                else:
                    token=self.token()
                    if token:
                        with connect(config.db) as db:db.execute("DELETE FROM sessions WHERE digest=?",(digest(token),))
                    self.respond(200,{"ok":True},cookie("",config.secure,0))
            except Problem as ex:self.respond(ex.status,{"error":ex.reason})
            except Exception:
                self.respond(500,{"error":"Временно недоступно. Повторите позже."})
    return Handler

def csvsafe(value):
    # Prevent formulas when CSV opens in spreadsheet software.
    if value is None:return ""
    value=str(value)
    return "'"+value if value.lstrip()[:1] in ("=","+","-","@") or value[:1] in ("\t","\r","\n") else value

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,default=ROOT/"private"/"leads.sqlite3")
    sub=parser.add_subparsers(dest="command",required=True)
    serve=sub.add_parser("serve")
    serve.add_argument("--port",default=8080,type=int)
    serve.add_argument("--host",default="127.0.0.1",choices=("127.0.0.1","localhost"))
    serve.add_argument("--live",action="store_true",help="Enable actual lead capture only after privacy review")
    serve.add_argument("--origin",default="")
    serve.add_argument("--local-insecure-test",action="store_true",help="For local synthetic test, never production")
    serve.add_argument("--privacy-text",default=os.getenv("AI_FUNNEL_PRIVACY_TEXT",""))
    serve.add_argument("--privacy-url",default=os.getenv("AI_FUNNEL_PRIVACY_URL",""))
    serve.add_argument("--consent-version",default=os.getenv("AI_FUNNEL_CONSENT_VERSION",""))
    serve.add_argument("--behind-proxy",action="store_true",help="Take visitor address from X-Forwarded-For set by your own reverse proxy")
    check=sub.add_parser("check",help="Check mail, CRM and captcha settings; sends one test mail to duty address");check.add_argument("--origin",default="")
    retry=sub.add_parser("retry",help="Queue failed deliveries again")
    export=sub.add_parser("export");export.add_argument("destination",type=Path)
    purge=sub.add_parser("purge");purge.add_argument("--days",type=int,required=True)
    staff=sub.add_parser("add-staff",help="Create an employee account for the leads workspace");staff.add_argument("login");staff.add_argument("display");staff.add_argument("--manager",action="store_true",help="Sees all leads")
    role=sub.add_parser("set-role",help="Change what an employee can see");role.add_argument("login");role.add_argument("role",choices=("manager","employee"))
    sub.add_parser("merge",help="Join cards with the same email")
    drop=sub.add_parser("remove-staff");drop.add_argument("login")
    delete=sub.add_parser("delete");delete.add_argument("--id",type=int,required=True)
    args=parser.parse_args()
    args.db=args.db.expanduser().resolve()
    try:args.links=integrations.Settings()
    except ValueError:parser.error("AI_FUNNEL_SMTP_PORT должен быть числом.")
    args.wake=threading.Event()
    if args.command=="serve":
        args.origin=args.origin or "http://127.0.0.1:"+str(args.port)
        args.secure=args.origin.startswith("https://")
        if args.live:
            if not (args.privacy_text and args.privacy_url and args.consent_version):parser.error("Live mode requires approved privacy notice, HTTPS privacy URL and consent version.")
            if not valid_origin(args.origin,args.local_insecure_test):parser.error("Use a valid HTTPS origin or explicit loopback test mode.")
            privacy=urlsplit(args.privacy_url)
            if privacy.scheme!="https" or not privacy.hostname or privacy.username or privacy.password:parser.error("Privacy URL must be approved HTTPS page.")
            args.origin=args.origin.rstrip("/")
            if args.links.problems():parser.error(" ".join(args.links.problems()))
            init_db(args.db)
            integrations.start(functools.partial(connect,args.db),args.links,args.origin,load_request,args.wake)
        # demo need not persist any data, even GET /api/session
        if not args.live:
            class DemoHandler(make_handler(args)):
                def do_GET(self):
                    if urlsplit(self.path).path=="/api/session":self.respond(200,{"ok":False})
                    else:super().do_GET()
            handler=DemoHandler
        else:handler=make_handler(args)
        server=ThreadingHTTPServer((args.host,args.port),handler)
        print(f"Serving on {args.host}:{args.port} ({'live' if args.live else 'demo'})",flush=True)
        try:server.serve_forever()
        except KeyboardInterrupt:pass
        finally:server.server_close()
    elif args.command=="check":
        if args.links.problems():parser.error(" ".join(args.links.problems()))
        sys.exit(0 if integrations.check(args.links,args.origin or "адрес не указан") else 1)
    elif args.command=="add-staff":
        password=getpass.getpass("Пароль (от 12 символов): ")
        if password!=getpass.getpass("Повторите пароль: "):parser.error("Пароли различаются.")
        init_db(args.db)
        try:
            with connect(args.db) as db:add_staff(db,args.login,args.display,password,args.manager)
        except (ValueError,sqlite3.IntegrityError) as ex:parser.error(str(ex) if isinstance(ex,ValueError) else "Такой логин или имя уже есть.")
        print("Сотрудник добавлен.")
    else:
        if not args.db.is_file():parser.error("Database does not exist.")
        init_db(args.db)
        if args.command=="export":
            with connect(args.db) as db:
                rows=db.execute("""SELECT l.id,datetime(l.created,'unixepoch'),l.name,l.company,l.email,l.role,l.consent_version,
                    r.interest,datetime(r.created,'unixepoch'),r.consent_version,r.score,r.scenarios,r.case_text,r.calc_text,l.phone,l.news,l.source,l.campaign,l.stage,l.owner,l.next_text,l.next_date,r.timing,r.comment
                    FROM leads l LEFT JOIN requests r ON l.id=r.lead_id ORDER BY l.id,r.id""")
                fd=os.open(args.destination,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                with os.fdopen(fd,"w",encoding="utf-8-sig",newline="") as out:
                    writer=csv.writer(out)
                    writer.writerow(["lead_id","created_utc","name","company","email","role","lead_consent_version","interest","request_utc","request_consent_version","readiness_score","scenarios","case","calculation","phone","news_consent","source","campaign","stage","owner","next_step","next_date","timing","comment"])
                    for row in rows:writer.writerow(map(csvsafe,row))
            print("Export complete.")
        elif args.command=="set-role":
            with connect(args.db) as db:print("Изменено:",db.execute("UPDATE staff SET manager=? WHERE login=?",(int(args.role=="manager"),args.login)).rowcount)
        elif args.command=="merge":
            with connect(args.db) as db:print("Объединено карточек:",merge(db))
        elif args.command=="remove-staff":
            with connect(args.db) as db:print("Удалено:",db.execute("DELETE FROM staff WHERE login=?",(args.login,)).rowcount)
        elif args.command=="retry":
            with connect(args.db) as db:print("Поставлено в очередь:",db.execute("UPDATE outbox SET state='wait',tries=0,due=0 WHERE state='failed'").rowcount)
        elif args.command=="purge":
            if args.days<1:parser.error("Retention days must be positive.")
            with connect(args.db) as db:
                edge=int(time.time())-args.days*86400
                # срок считаем от последнего обращения: регистрации, заявки или записи сотрудника
                cur=db.execute("DELETE FROM leads WHERE created<? AND id NOT IN (SELECT lead_id FROM requests WHERE created>=?) AND id NOT IN (SELECT lead_id FROM touches WHERE day>=?)",(edge,edge,datetime.date.fromtimestamp(edge).isoformat()))
                db.execute("DELETE FROM sessions WHERE expires<=?",(int(time.time()),))
                print("Deleted records:",cur.rowcount)
        else:
            with connect(args.db) as db:print("Deleted records:",db.execute("DELETE FROM leads WHERE id=?",(args.id,)).rowcount)

if __name__=="__main__":main()

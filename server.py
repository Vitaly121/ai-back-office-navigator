"""Portable pilot backend: run only on a trusted local machine or behind reviewed HTTPS proxy."""
import argparse, contextlib, csv, hashlib, json, math, os, re, secrets, sqlite3, sys, threading, time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
LIMIT = 8192
SESSION_LIFE = 8 * 3600
ROLES = {"Руководитель компании", "Финансы", "Закупки", "HR", "Договоры / юристы", "Внутренний сервис", "ИТ / цифровизация", "Другое"}
INTEREST = {"Мини", "Старт", "Внедрение"}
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
"""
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
        db.executescript(SCHEMA)
        have={row[1] for row in db.execute("PRAGMA table_info(requests)")}
        if "score" not in have:db.execute("ALTER TABLE requests ADD COLUMN score INTEGER")
        for col in ("case_text","calc_text"):
            if col not in have:db.execute(f"ALTER TABLE requests ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        if "scenarios" not in have:db.execute("ALTER TABLE requests ADD COLUMN scenarios TEXT NOT NULL DEFAULT ''")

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

def load_catalog():
    """Названия и показатели берём из index.html, чтобы список на сервере не расходился с сайтом."""
    html=(ROOT/"index.html").read_text(encoding="utf-8")
    block=html[html.index("const CASES=["):html.index("/* КЕЙСЫ: конец */")]
    cases={}
    for line in block.splitlines():
        if line.startswith("{\"id\""):
            c=json.loads(re.sub(r',"f":p=>.*$',"}",line));cases[c["id"]]=c
    names=dict(re.findall(r"\{id:'(\w+)',fn:'\w+',name:'([^']+)'",html))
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
    return f"Часов в месяц {show(round(hours,1))}, чистый эффект за первый год {show(round(12*(cash-opex)-capex-pkg))} ₽. "+". ".join(lines)+f". Разовые затраты {show(capex)} ₽, поддержка {show(opex)} ₽ в месяц, пакет {show(pkg)} ₽"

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

def cookie(value, secure, age):
    return "ai_funnel="+value+"; HttpOnly; SameSite=Strict; Path=/; Max-Age="+str(age)+("; Secure" if secure else "")

def make_handler(config):
    class Handler(BaseHTTPRequestHandler):
        timeout=15
        def log_message(self, fmt, *args):
            # No contact details, IP address or raw request URI in logs.
            return
        def common(self):
            self.send_header("Content-Security-Policy","default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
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
        def token(self):
            try:
                c=cookies.SimpleCookie();c.load(self.headers.get("Cookie",""))
                t=c["ai_funnel"].value
                return t if re.fullmatch(r"[A-Za-z0-9_-]{40,70}",t) else None
            except (KeyError,cookies.CookieError):return None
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
                self.respond(200,{"mode":"live" if config.live else "demo",
                                  "privacy_text":config.privacy_text,"privacy_url":config.privacy_url})
            elif path=="/api/session":
                with connect(config.db) as db:
                    self.respond(200,{"ok":bool(self.get_lead(db))})
            else:self.respond(404,{"error":"Страница не найдена."})
        def do_POST(self):
            try:
                path=urlsplit(self.path).path
                if path not in ("/api/lead","/api/request","/api/logout"):raise Problem(404,"Страница не найдена.")
                if not config.live:raise Problem(403,"Демонстрационный режим: данные не собираются.")
                now=int(time.time())
                if path!="/api/logout" and not allowed(self.client_address[0],now):raise Problem(429,"Слишком много запросов. Повторите через 10 минут.")
                body=self.json_body()
                if path=="/api/lead":
                    if body.get("consent") is not True:raise Problem(400,"Необходимо согласие.")
                    name,company,email,role=clean(body.get("name"),120),clean(body.get("company"),150),clean(body.get("email"),254),clean(body.get("role"),60)
                    if not EMAIL.fullmatch(email) or role not in ROLES:raise Problem(400,"Проверьте email и роль.")
                    token=secrets.token_urlsafe(32)
                    old=self.token()
                    with connect(config.db) as db:
                        db.execute("DELETE FROM sessions WHERE expires<=?",(now,))
                        if old:db.execute("DELETE FROM sessions WHERE digest=?",(digest(old),))
                        lead_id=db.execute("INSERT INTO leads(created,name,company,email,role,consent_version,contact_consent) VALUES (?,?,?,?,?,?,1)",(now,name,company,email,role,config.consent_version)).lastrowid
                        db.execute("INSERT INTO sessions VALUES (?,?,?)",(digest(token),lead_id,now+SESSION_LIFE))
                    self.respond(201,{"ok":True},cookie(token,config.secure,SESSION_LIFE))
                elif path=="/api/request":
                    interest=clean(body.get("interest"),60)
                    if body.get("consent") is not True or interest not in INTEREST:raise Problem(400,"Проверьте согласие и направление.")
                    score,scenarios=diagnosis(body.get("diagnosis"))
                    case,calc=case_text(body.get("case")),calc_text(body.get("calc"))
                    with connect(config.db) as db:
                        lead=self.get_lead(db)
                        if lead is None:raise Problem(401,"Сначала откройте доступ.")
                        db.execute("INSERT INTO requests(lead_id,created,interest,consent_version,consent,score,scenarios,case_text,calc_text) VALUES (?,?,?,?,1,?,?,?,?)",(lead,now,interest,config.consent_version,score,scenarios,case,calc))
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
    export=sub.add_parser("export");export.add_argument("destination",type=Path)
    purge=sub.add_parser("purge");purge.add_argument("--days",type=int,required=True)
    delete=sub.add_parser("delete");delete.add_argument("--id",type=int,required=True)
    args=parser.parse_args()
    args.db=args.db.expanduser().resolve()
    if args.command=="serve":
        args.origin=args.origin or "http://127.0.0.1:"+str(args.port)
        args.secure=args.origin.startswith("https://")
        if args.live:
            if not (args.privacy_text and args.privacy_url and args.consent_version):parser.error("Live mode requires approved privacy notice, HTTPS privacy URL and consent version.")
            if not valid_origin(args.origin,args.local_insecure_test):parser.error("Use a valid HTTPS origin or explicit loopback test mode.")
            privacy=urlsplit(args.privacy_url)
            if privacy.scheme!="https" or not privacy.hostname or privacy.username or privacy.password:parser.error("Privacy URL must be approved HTTPS page.")
            args.origin=args.origin.rstrip("/")
        if args.live:init_db(args.db)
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
    else:
        if not args.db.is_file():parser.error("Database does not exist.")
        init_db(args.db)
        if args.command=="export":
            with connect(args.db) as db:
                rows=db.execute("""SELECT l.id,datetime(l.created,'unixepoch'),l.name,l.company,l.email,l.role,l.consent_version,
                    r.interest,datetime(r.created,'unixepoch'),r.consent_version,r.score,r.scenarios,r.case_text,r.calc_text
                    FROM leads l LEFT JOIN requests r ON l.id=r.lead_id ORDER BY l.id,r.id""")
                fd=os.open(args.destination,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                with os.fdopen(fd,"w",encoding="utf-8-sig",newline="") as out:
                    writer=csv.writer(out)
                    writer.writerow(["lead_id","created_utc","name","company","email","role","lead_consent_version","interest","request_utc","request_consent_version","readiness_score","scenarios","case","calculation"])
                    for row in rows:writer.writerow(map(csvsafe,row))
            print("Export complete.")
        elif args.command=="purge":
            if args.days<1:parser.error("Retention days must be positive.")
            with connect(args.db) as db:
                cur=db.execute("DELETE FROM leads WHERE created<?",(int(time.time())-args.days*86400,))
                db.execute("DELETE FROM sessions WHERE expires<=?",(int(time.time()),))
                print("Deleted records:",cur.rowcount)
        else:
            with connect(args.db) as db:print("Deleted records:",db.execute("DELETE FROM leads WHERE id=?",(args.id,)).rowcount)

if __name__=="__main__":main()

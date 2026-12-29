"""Подключения к внешним сервисам: письма (SMTP), CRM YouGile, защита форм Yandex SmartCaptcha.
Всё выключено, пока не заданы настройки. Ключи берутся только из переменных окружения и не попадают в журнал и на страницу."""
import html, json, os, smtplib, ssl, sys, threading, time, urllib.error, urllib.parse, urllib.request
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

CAPTCHA_HOST="https://smartcaptcha.cloud.yandex.ru"
RETRY=(60,300,1800,7200,21600,86400)  # паузы между попытками: от минуты до суток
TIMEOUT=10
SCHEMA="""
CREATE TABLE IF NOT EXISTS outbox (
 id INTEGER PRIMARY KEY,
 request_id INTEGER NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
 kind TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0, due INTEGER NOT NULL,
 state TEXT NOT NULL DEFAULT 'wait', error TEXT NOT NULL DEFAULT '',
 UNIQUE(request_id,kind)
);
"""
KINDS={"duty":"письмо дежурному","client":"письмо клиенту","crm":"сделка в YouGile"}
NO_CERT="на сервере нет корневых сертификатов (пакет ca-certificates)"
CAPTCHA_ERROR=[""]  # последняя неполадка капчи, её видит сотрудник
class Failed(Exception):
    """Причина без адресов, ключей и текста ответа: её видит сотрудник."""

class Settings:
    def __init__(self,env=os.environ):
        get=lambda k:env.get("AI_FUNNEL_"+k,"").strip()
        self.smtp_host,self.smtp_user,self.smtp_password=get("SMTP_HOST"),get("SMTP_USER"),get("SMTP_PASSWORD")
        self.smtp_port=int(get("SMTP_PORT") or 465)
        self.mail_from,self.duty=get("MAIL_FROM"),[x.strip() for x in get("DUTY_EMAILS").split(",") if x.strip()]
        self.confirm=get("CLIENT_CONFIRM")=="1"
        self.yougile_key,self.yougile_column=get("YOUGILE_KEY"),get("YOUGILE_COLUMN")
        self.yougile_url=get("YOUGILE_URL") or "https://yougile.com/api-v2"
        self.captcha_site,self.captcha_secret=get("CAPTCHA_SITE_KEY"),get("CAPTCHA_SERVER_KEY")
        self.captcha_url=CAPTCHA_HOST+"/validate"
        self.staff_mail=get("STAFF_MAIL")=="1"  # письмо клиенту из карточки, отправляет сотрудник
        self.metrika=get("METRIKA_ID")  # счётчик загружается только после согласия посетителя
        self.smtp_plain_test=False  # только для тестов на своём компьютере
    @property
    def mail(self):return bool(self.smtp_host)
    @property
    def crm(self):return bool(self.yougile_key)
    @property
    def captcha(self):return bool(self.captcha_site)
    def problems(self):
        out=[]
        if self.mail and not(self.smtp_user and self.smtp_password and self.mail_from and self.duty):out.append("Почта: нужны SMTP_USER, SMTP_PASSWORD, MAIL_FROM и DUTY_EMAILS.")
        if self.mail and self.smtp_port not in(465,587) and not self.smtp_plain_test:out.append("Почта: порт 465 или 587, без шифрования письма не отправляем.")
        if self.staff_mail and not self.mail:out.append("Письма из карточки: сначала настройте почту.")
        if self.metrika and not self.metrika.isdigit():out.append("Яндекс Метрика: номер счётчика состоит только из цифр.")
        if self.confirm and not self.mail:out.append("Письмо клиенту: сначала настройте почту.")
        if self.confirm and not self.captcha:out.append("Письмо клиенту: сначала включите SmartCaptcha, иначе через форму можно слать письма на чужие адреса.")
        if bool(self.yougile_key)!=bool(self.yougile_column):out.append("YouGile: нужны и YOUGILE_KEY, и YOUGILE_COLUMN.")
        if bool(self.captcha_site)!=bool(self.captcha_secret):out.append("SmartCaptcha: нужны оба ключа, клиента и сервера.")
        return out
    def kinds(self):return (["duty"] if self.mail else [])+(["client"] if self.mail and self.confirm else [])+(["crm"] if self.crm else [])

class NoRedirect(urllib.request.HTTPRedirectHandler):
    # ключ не должен уйти на другой адрес вслед за перенаправлением
    def redirect_request(self,*a,**k):return None
OPENER=urllib.request.build_opener(NoRedirect)

def call(url,data=None,headers=None,method=None):
    req=urllib.request.Request(url,data=data,headers=headers or {},method=method)
    try:
        with OPENER.open(req,timeout=TIMEOUT) as r:return r.status,r.read(65536)
    except urllib.error.HTTPError as e:return e.code,b""
    except (urllib.error.URLError,OSError,ValueError) as e:raise Failed(NO_CERT if isinstance(getattr(e,'reason',e),ssl.SSLCertVerificationError) else "сервис не отвечает") from None

# ---------- защита форм
def human(settings,token,ip):
    """True, если проверка пройдена. При сбое самого сервиса пропускаем, так советует его документация: работает ограничение частоты."""
    if not settings.captcha:return True
    if not isinstance(token,str) or not 1<=len(token)<=4096:return False
    body=urllib.parse.urlencode({"secret":settings.captcha_secret,"token":token,"ip":ip}).encode()
    try:status,data=call(settings.captcha_url,body,{"Content-Type":"application/x-www-form-urlencoded"})
    except Failed as e:status,data=str(e),b""
    CAPTCHA_ERROR[0]="" if status==200 else "ключ сервера не принят, форма принимает всех" if status in(401,403) else f"проверка пропущена, {status if isinstance(status,str) else 'код '+str(status)}"
    if status!=200:print("SmartCaptcha:",CAPTCHA_ERROR[0],file=sys.stderr,flush=True);return True
    try:return json.loads(data).get("status")=="ok"
    except (ValueError,AttributeError):return True

# ---------- письма
def send_mail(settings,to,subject,text,auto=True):
    m=EmailMessage();m["From"],m["To"],m["Subject"]=settings.mail_from,", ".join(to),subject
    m["Date"],m["Message-ID"]=formatdate(localtime=True),make_msgid(domain=settings.mail_from.rsplit("@",1)[-1].strip("> "))
    if auto:m["Auto-Submitted"]="auto-generated"
    m.set_content(text)
    tls=ssl.create_default_context();tls.minimum_version=ssl.TLSVersion.TLSv1_2
    try:
        if settings.smtp_plain_test:box=smtplib.SMTP(settings.smtp_host,settings.smtp_port,timeout=TIMEOUT)
        elif settings.smtp_port==465:box=smtplib.SMTP_SSL(settings.smtp_host,465,timeout=TIMEOUT,context=tls)
        else:box=smtplib.SMTP(settings.smtp_host,settings.smtp_port,timeout=TIMEOUT);box.starttls(context=tls)
        with box:
            if not settings.smtp_plain_test:box.login(settings.smtp_user,settings.smtp_password)
            box.send_message(m)
    except smtplib.SMTPAuthenticationError:raise Failed("почта: неверный логин или ключ") from None
    except smtplib.SMTPRecipientsRefused:raise Failed("почта: адрес получателя не принят") from None
    except smtplib.SMTPResponseException as e:raise Failed(f"почта: отказ сервера, код {e.smtp_code}") from None
    except ssl.SSLCertVerificationError:raise Failed("почта: "+NO_CERT) from None
    except (smtplib.SMTPException,OSError,ValueError):raise Failed("почта: нет связи с сервером") from None

def duty_text(a,origin):
    # в письме нет имени, почты, телефона и вопроса: они только в разделе «Заявки» за паролем
    return f"""Новая заявка № {a['id']}.

Балл: {a['points']} ({a['heat']})
Интерес: {a['interest']}
Хочет начать: {a['timing'] or 'не указано'}

Открыть заявку: {origin}/#team
Контакты видны после входа.
"""
def client_text(a):
    return f"""Здравствуйте!

Мы получили вашу заявку на разбор: продукт «{a['interest']}». Консультант изучит ответы и расчёт и свяжется с вами, чтобы предложить время встречи.

Если вы не отправляли заявку, просто ответьте на это письмо, и мы удалим данные.

Strategy Partners
"""

# ---------- CRM
def crm_task(settings,a,origin):
    esc=lambda v:html.escape(str(v))
    lines=[f"Балл: {a['points']} ({a['heat']})",f"Интерес: {a['interest']}",f"Хочет начать: {a['timing'] or 'не указано'}",f"Контакты и ответы: {origin}/#team"]
    body={"title":f"Заявка № {a['id']} · {a['company']} · {a['points']}","columnId":settings.yougile_column,"description":"<br>".join(esc(x) for x in lines)}
    status,_=call(settings.yougile_url+"/tasks",json.dumps(body,ensure_ascii=False).encode(),{"Content-Type":"application/json","Authorization":"Bearer "+settings.yougile_key})
    if status in(401,403):raise Failed("YouGile: ключ не принят")
    if status==404:raise Failed("YouGile: колонка не найдена")
    if not 200<=status<300:raise Failed(f"YouGile: отказ, код {status}")

# ---------- очередь
def enqueue(db,settings,request_id,now):
    for kind in settings.kinds():
        # клиенту не больше одного письма в сутки на адрес, сколько бы заявок ни пришло
        if kind=="client" and db.execute("SELECT 1 FROM outbox o JOIN requests r ON r.id=o.request_id JOIN leads l ON l.id=r.lead_id WHERE o.kind='client' AND r.created>? AND lower(l.email)=(SELECT lower(l2.email) FROM leads l2 JOIN requests r2 ON r2.lead_id=l2.id WHERE r2.id=?)",(now-86400,request_id)).fetchone():continue
        db.execute("INSERT OR IGNORE INTO outbox(request_id,kind,due) VALUES(?,?,?)",(request_id,kind,now))

def deliver(settings,origin,kind,a):
    if kind=="duty":send_mail(settings,settings.duty,f"Новая заявка № {a['id']}, балл {a['points']}",duty_text(a,origin))
    elif kind=="client":send_mail(settings,[a["email"]],"Мы получили вашу заявку",client_text(a))
    else:crm_task(settings,a,origin)

def step(connect,settings,origin,load,now=None):
    """Отправляет всё, что пора. База не блокируется, пока отвечает внешний сервис."""
    now=int(now or time.time());sent=0
    kinds=settings.kinds()
    if not kinds:return 0
    with connect() as db:rows=db.execute(f"SELECT id,request_id,kind,tries FROM outbox WHERE state='wait' AND due<=? AND kind IN ({','.join('?'*len(kinds))}) ORDER BY due,id LIMIT 20",(now,*kinds)).fetchall()
    for job,request_id,kind,tries in rows:
        with connect() as db:a=load(db,request_id)
        if a is None:continue  # контакт удалили, запись очереди уйдёт вместе с ним
        try:deliver(settings,origin,kind,a);state,error,due=("done","",now);sent+=1
        except Failed as e:
            tries+=1;error=str(e);last=tries>len(RETRY);state="failed" if last else "wait";due=now if last else now+RETRY[tries-1]
            print(f"Не доставлено: {KINDS[kind]}, заявка {request_id}, попытка {tries}: {error}",file=sys.stderr,flush=True)
        with connect() as db:db.execute("UPDATE outbox SET state=?,error=?,due=?,tries=? WHERE id=?",(state,error,due,tries,job))
    return sent

def troubles(db):
    return [{"request":r,"what":KINDS.get(k,k),"error":e,"final":s=="failed"} for r,k,e,s in db.execute("SELECT request_id,kind,error,state FROM outbox WHERE error<>'' AND state<>'done' ORDER BY id DESC LIMIT 20")]+([{"request":None,"what":"защита форм","error":CAPTCHA_ERROR[0],"final":CAPTCHA_ERROR[0].startswith("ключ")}] if CAPTCHA_ERROR[0] else [])

def start(connect,settings,origin,load,wake):
    def loop():
        while True:
            wake.wait(20);wake.clear()
            try:step(connect,settings,origin,load)
            except Exception as e:print("Очередь отправки:",type(e).__name__,file=sys.stderr,flush=True)
    threading.Thread(target=loop,daemon=True,name="outbox").start()

def check(settings,origin):
    """Проверка настроек на сервере: пробное письмо дежурному, доступ к колонке YouGile, ключ капчи."""
    ok=True
    def line(name,on,test):
        nonlocal ok
        if not on:print(f"{name}: выключено");return
        try:print(f"{name}: {test()}")
        except Failed as e:ok=False;print(f"{name}: ОШИБКА, {e}")
    def yougile():
        status,_=call(settings.yougile_url+"/columns/"+urllib.parse.quote(settings.yougile_column,safe=""),headers={"Authorization":"Bearer "+settings.yougile_key})
        if status!=200:raise Failed({401:"ключ не принят",403:"ключ не принят",404:"колонка не найдена"}.get(status,f"код {status}"))
        return "ключ и колонка подходят"
    def captcha():
        status,data=call(settings.captcha_url,urllib.parse.urlencode({"secret":settings.captcha_secret,"token":"check"}).encode())
        if status in(401,403):raise Failed("ключ сервера не принят")
        if status!=200:raise Failed(f"код {status}")
        if "Authentication" in str(json.loads(data).get("message","")):raise Failed("ключ сервера не принят")
        return "сервис отвечает"
    def mail():send_mail(settings,settings.duty,"Проверка почты сервиса заявок",f"Почта настроена. Сервис: {origin}\n");return "пробное письмо отправлено дежурному"
    line("Почта",settings.mail,mail);line("YouGile",settings.crm,yougile);line("SmartCaptcha",settings.captcha,captcha)
    return ok

"""Проверка подключений на имитациях почты, CRM и капчи. Настоящие сервисы не вызываются."""
import contextlib, email, email.policy, functools, http.client, io, json, os, socketserver, subprocess, sys, tempfile, threading, time, types, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import integrations as I, server
from test_server import port
MAILS,CALLS,STATE=[],[],{"code":201,"captcha":"ok","smtp":250}
class Smtp(socketserver.StreamRequestHandler):
    def handle(self):
        say=lambda t:self.wfile.write((t+"\r\n").encode());say("220 test");to=[]
        while line:=self.rfile.readline().decode():
            c=line[:4].upper()
            if c in("EHLO","HELO"):say("250 test")
            elif c=="RCPT":to.append(line.split(":",1)[1].strip().strip("<>"));say(f"{STATE['smtp']} ok")
            elif c=="DATA":
                say("354 go");body=b""
                while (x:=self.rfile.readline())!=b".\r\n":body+=x
                MAILS.append((to,email.message_from_bytes(body,policy=email.policy.default)));say("250 ok")
            elif c=="QUIT":say("221 bye");return
            else:say("250 ok")
class Web(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_POST(self):
        raw=self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path=="/validate":
            q=dict(urllib.parse.parse_qsl(raw));CALLS.append(("captcha",q));code=200 if STATE["captcha"]!="down" else 500
            out={"status":"ok" if STATE["captcha"]=="ok" and q["token"]=="good" else "failed","message":""}
        else:CALLS.append((self.path,json.loads(raw),self.headers.get("Authorization")));code=STATE["code"];out={"id":"1"}
        data=json.dumps(out).encode();self.send_response(code)
        if code==302:self.send_header("Location","/stolen")
        self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
def serve(cls,handler):
    s=cls(("127.0.0.1",0),handler);s.daemon_threads=True;threading.Thread(target=s.serve_forever,daemon=True).start();return s.server_address[1]
class Threaded(socketserver.ThreadingTCPServer):allow_reuse_address=True
PII=("Анна Секретная","secret@example.invalid","+7 999","личный вопрос")
def main():
    sp,wp=serve(Threaded,Smtp),serve(ThreadingHTTPServer,Web);web=f"http://127.0.0.1:{wp}"
    env={"AI_FUNNEL_SMTP_HOST":"127.0.0.1","AI_FUNNEL_SMTP_PORT":str(sp),"AI_FUNNEL_SMTP_USER":"u","AI_FUNNEL_SMTP_PASSWORD":"smtp-secret","AI_FUNNEL_MAIL_FROM":"SP <site@example.invalid>","AI_FUNNEL_DUTY_EMAILS":"duty@example.invalid, boss@example.invalid","AI_FUNNEL_CLIENT_CONFIRM":"1",
         "AI_FUNNEL_YOUGILE_KEY":"crm-secret","AI_FUNNEL_YOUGILE_COLUMN":"col-1","AI_FUNNEL_YOUGILE_URL":web,"AI_FUNNEL_CAPTCHA_SITE_KEY":"site-key","AI_FUNNEL_CAPTCHA_SERVER_KEY":"captcha-secret"}
    # настройки: пустые ничего не включают, неполные не дают запуститься
    off=I.Settings({});assert off.kinds()==[] and off.problems()==[] and I.human(off,None,"")
    assert I.Settings({k:v for k,v in env.items() if "PASSWORD" not in k}).problems() and I.Settings({**env,"AI_FUNNEL_SMTP_PORT":"25"}).problems()
    assert any("чужие адреса" in x for x in I.Settings({k:v for k,v in env.items() if "CAPTCHA" not in k}).problems())
    assert I.Settings({"AI_FUNNEL_YOUGILE_KEY":"x"}).problems() and I.Settings({"AI_FUNNEL_CAPTCHA_SITE_KEY":"x"}).problems()
    s=I.Settings(env);s.smtp_plain_test=True;s.captcha_url=web+"/validate";assert s.problems()==[]
    # балл совпадает с правилом на странице (те же случаи в test_team.js)
    assert (server.points("HR",False,None,"",0,0),server.points("Финансы",True,81,"В ближайший месяц",1,1),server.points("HR",True,None,"",0,0))==(5,100,35)
    with tempfile.TemporaryDirectory() as d,contextlib.redirect_stderr(io.StringIO()) as log:
        db=Path(d)/"t.sqlite3";server.init_db(db);con=functools.partial(server.connect,db);run=lambda now:I.step(con,s,"https://site.example",server.load_request,now);T=1_800_000_000
        def ask(lead,now):
            with con() as c:rid=c.execute("INSERT INTO requests(lead_id,created,interest,consent_version,consent,score,timing,comment) VALUES(?,?,'Старт','v',1,81,'В ближайший месяц','личный вопрос')",(lead,now)).lastrowid;I.enqueue(c,s,rid,now);return rid
        with con() as c:
            for mail in ("secret@example.invalid","SECRET@example.invalid"):c.execute("INSERT INTO leads(created,name,company,email,role,consent_version,contact_consent,phone) VALUES(?,'Анна Секретная','ООО <b>Ромашка</b>',?,'Финансы','v',1,'+7 999')",(T,mail))
        first=ask(1,T);assert run(T)==3 and len(MAILS)==2
        duty=next(m for to,m in MAILS if to==["duty@example.invalid","boss@example.invalid"]);client=next(m for to,m in MAILS if to==["secret@example.invalid"])
        text=duty["Subject"]+duty.get_content();assert "№ 1" in text and "балл 80" in text and "https://site.example/#team" in text and not any(x in text for x in PII),text
        assert "Старт" in client.get_content() and not any(x in client.get_content() for x in ("Анна","личный"))
        path,task,auth=CALLS[-1];assert path=="/tasks" and auth=="Bearer crm-secret" and task["columnId"]=="col-1" and "Ромашка" in task["title"] and not any(x in json.dumps(task,ensure_ascii=False) for x in PII),task
        assert "<b>" not in task["description"] and "<br>" in task["description"]
        assert run(T+99)==0,"второй раз не отправляем"
        # сбой CRM: письма уходят, сделка ждёт, паузы растут, после последней попытки останавливаемся
        MAILS.clear();STATE["code"]=500;second=ask(2,T+100);assert run(T+100)==1,"дежурному ушло, клиенту второе письмо за сутки не ушло"
        assert len(MAILS)==1 and run(T+130)==0;before=len(CALLS);now=T+100
        for gap in I.RETRY:now+=gap;assert run(now-1)==0 and run(now)==0
        assert len(CALLS)-before==len(I.RETRY) and run(now+10**6)==0
        with con() as c:bad=I.troubles(c);assert bad==[{"request":second,"what":"сделка в YouGile","error":"YouGile: отказ, код 500","final":True}],bad
        # перенаправление не уносит ключ на другой адрес
        STATE["code"]=302;ask(1,T+10**7);run(T+10**7);assert all(x[0]!="/stolen" for x in CALLS)
        STATE["code"]=201;STATE["smtp"]=550;ask(2,T+2*10**7);run(T+2*10**7)
        with con() as c:assert any("не принят" in x["error"] for x in I.troubles(c));c.execute("DELETE FROM leads");assert c.execute("SELECT count(*) FROM outbox").fetchone()[0]==0
        assert not any(x in log.getvalue() for x in PII+("smtp-secret","crm-secret","site@example","duty@")),log.getvalue()
        # капча
        assert I.human(s,"good","1.2.3.4") and CALLS[-1][1]=={"secret":"captcha-secret","token":"good","ip":"1.2.3.4"} and not I.human(s,"bad","") and not I.human(s,None,"") and not I.human(s,"x"*5000,"")
        STATE["captcha"]="down";assert I.human(s,"good","")
        with con() as c:assert I.troubles(c)[0]["what"]=="защита форм"
        s.captcha_url="http://127.0.0.1:1/";assert I.human(s,"good","");STATE["captcha"]="ok";s.captcha_url=web+"/validate";assert I.human(s,"good","")
        with con() as c:assert I.troubles(c)==[]
        # письмо из карточки: только сотрудник, только с согласием на материалы, след в истории
        db2=Path(d)/"mail.sqlite3";server.init_db(db2);p2=port();m=I.Settings({k:v for k,v in env.items() if "SMTP" in k or "MAIL" in k}|{"AI_FUNNEL_STAFF_MAIL":"1"});m.smtp_plain_test=True;STATE["smtp"]=250;MAILS.clear()
        assert I.Settings({"AI_FUNNEL_STAFF_MAIL":"1"}).problems() and I.Settings({"AI_FUNNEL_METRIKA_ID":"12<"}).problems()
        m.metrika="123";conf=types.SimpleNamespace(db=db2,live=True,links=m,secure=False,origin=f"http://127.0.0.1:{p2}",behind_proxy=False,privacy_text="t",privacy_url="u",consent_version="v",wake=threading.Event())
        with server.connect(db2) as c:
            server.add_staff(c,"anna","Анна Т.","synthetic-pass-1");server.add_staff(c,"petr","Пётр П.","synthetic-pass-2")
            c.execute("INSERT INTO leads(created,name,company,email,role,consent_version,contact_consent,owner) VALUES(1,'К','Ф','secret@example.invalid','HR','v',1,'Анна Т.')")
        web2=ThreadingHTTPServer(("127.0.0.1",p2),server.make_handler(conf));threading.Thread(target=web2.serve_forever,daemon=True).start()
        def team(action,body,cookie=""):
            c=http.client.HTTPConnection("127.0.0.1",p2,timeout=4);c.request("POST","/api/team/"+action,json.dumps(body),{"Origin":conf.origin,"Content-Type":"application/json","Cookie":cookie});r=c.getresponse();out=r.status,(r.getheader("Set-Cookie") or "").split(";")[0];r.read();c.close();return out
        c=http.client.HTTPConnection("127.0.0.1",p2);c.request("GET","/");r=c.getresponse();r.read();assert "mc.yandex.ru" in r.getheader("Content-Security-Policy");c.close()
        anna,petr=(team("login",{"login":l,"password":w})[1] for l,w in (("anna","synthetic-pass-1"),("petr","synthetic-pass-2")));good={"id":1,"subject":"Встреча","text":"Добрый день!\nПредлагаю время.","material":False}
        assert team("mail",good)[0]==401 and team("mail",good,petr)[0]==404 and team("mail",{**good,"material":True},anna)[0]==403 and team("mail",{**good,"subject":"a\nBcc: x@example.invalid"},anna)[0]==400 and not MAILS
        assert team("mail",good,anna)[0]==200 and MAILS[0][0]==["secret@example.invalid"] and "Auto-Submitted" not in MAILS[0][1] and "Предлагаю" in MAILS[0][1].get_content()
        with server.connect(db2) as c:assert c.execute("SELECT channel,note,author FROM touches").fetchall()==[("Письмо","Отправлено с сайта: Встреча","Анна Т.")]
        STATE["smtp"]=550;assert team("mail",good,anna)[0]==502;STATE["smtp"]=250
        assert [team("mail",good,anna)[0] for _ in range(3)]==[200,200,429]
        web2.shutdown()
        # целиком через сервер: CRM включена, посетитель не ждёт, адрес берём от прокси
        p=port();origin=f"http://127.0.0.1:{p}";here=Path(__file__).resolve().parent;full={**os.environ,"PYTHONDONTWRITEBYTECODE":"1",**{k:v for k,v in env.items() if "YOUGILE" in k}}
        base=[sys.executable,"server.py","--db",str(Path(d)/"live.sqlite3")];live=["serve","--port",str(p),"--live","--local-insecure-test","--behind-proxy","--privacy-text","t","--privacy-url","https://example.invalid/p","--consent-version","v"]
        wrong=subprocess.run(base+live,cwd=here,env={**full,"AI_FUNNEL_YOUGILE_COLUMN":""},capture_output=True,text=True);assert wrong.returncode and "YOUGILE_COLUMN" in wrong.stderr
        proc=subprocess.Popen(base+live,cwd=here,env=full,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        try:
            assert "Serving" in proc.stdout.readline()
            def req(method,path,body=None,cookie=None,ip="203.0.113.5"):
                c=http.client.HTTPConnection("127.0.0.1",p,timeout=4);h={"Origin":origin,"X-Forwarded-For":"198.51.100.1, "+ip}
                if cookie:h["Cookie"]=cookie
                if body is not None:h["Content-Type"]="application/json"
                c.request(method,path,None if body is None else json.dumps(body),h);r=c.getresponse();out=r.status,r.read().decode(),r.getheader("Set-Cookie"),r.getheader("Content-Security-Policy");c.close();return out
            page=req("GET","/");assert "smartcaptcha" not in page[3] and not any(x in page[1]+req("GET","/api/config")[1] for x in ("crm-secret","col-1"))
            lead={"name":"Анна Секретная","company":"ООО Луч","email":"secret@example.invalid","role":"Финансы","consent":True};CALLS.clear()
            st,_,ck,_=req("POST","/api/lead",lead);t=time.time();assert st==201 and req("POST","/api/request",{"interest":"Старт","consent":True},ck.split(";")[0])[0]==201 and time.time()-t<1
            for _ in range(60):
                if CALLS:break
                time.sleep(.1)
            assert CALLS and "ООО Луч" in CALLS[0][1]["title"]
            codes=[req("POST","/api/lead",{**lead,"consent":False})[0] for _ in range(22)];assert codes[-1]==429 and req("POST","/api/lead",{**lead,"consent":False},ip="203.0.113.6")[0]==400
        finally:proc.terminate();proc.wait(timeout=3)
        # с капчей: ключ сайта виден, серверный нет, без проверки контакт не принимаем
        cap={k:v for k,v in env.items() if "CAPTCHA" in k};proc=subprocess.Popen(base+live,cwd=here,env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1",**cap},stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        try:
            assert "Serving" in proc.stdout.readline();page=req("GET","/");conf=req("GET","/api/config")[1]
            assert I.CAPTCHA_HOST in page[3] and "site-key" in conf and "captcha-secret" not in page[1]+conf and req("POST","/api/lead",lead,ip="203.0.113.9")[0]==403
        finally:proc.terminate();proc.wait(timeout=3)
    print("PASS: письма, CRM и капча: состав данных, повторы, отказы, ключи, прокси")
if __name__=="__main__":main()

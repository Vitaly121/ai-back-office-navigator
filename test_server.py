import os,subprocess,tempfile,time,socket,http.client,json,sqlite3
from pathlib import Path
import server

def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0));return s.getsockname()[1]
def rejected(check,value):
    try:check(value)
    except server.Problem as ex:return ex.status==400
    return False
def run():
    with tempfile.TemporaryDirectory() as d:
        db=Path(d)/"db.sqlite3";p=port();origin=f"http://127.0.0.1:{p}"
        env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"}
        proc=subprocess.Popen(["python3","server.py","--db",str(db),"serve","--port",str(p),"--live","--local-insecure-test","--privacy-text","Only synthetic contact","--privacy-url","https://example.invalid/privacy","--consent-version","test-v1"],cwd=Path(__file__).resolve().parent,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
        try:
            assert "Serving on" in proc.stdout.readline()
            def req(method,path,body=None,cookie=None,other_origin=False):
                c=http.client.HTTPConnection("127.0.0.1",p,timeout=3)
                h={"Origin":"http://wrong.invalid" if other_origin else origin}
                if cookie:h["Cookie"]=cookie
                if body is not None:h["Content-Type"]="application/json"
                c.request(method,path,body=None if body is None else json.dumps(body),headers=h)
                r=c.getresponse();data=r.read();header=r.getheader("Set-Cookie");c.close()
                return r.status,data,header
            assert req("GET","/")[0]==200
            assert json.loads(req("GET","/api/config")[1])["mode"]=="live"
            lead={"name":"Test","email":"demo@example.invalid","company":"Demo","role":"Финансы","consent":True}
            assert req("POST","/api/lead",{**lead,"consent":False})[0]==400
            assert req("POST","/api/lead",{**lead,"email":"bad"})[0]==400
            assert req("POST","/api/lead",lead,other_origin=True)[0]==403
            assert req("POST","/api/request",{"interest":"Старт","consent":True})[0]==401
            status,_,cookie=req("POST","/api/lead",lead)
            assert status==201 and "HttpOnly" in cookie and "SameSite=Strict" in cookie
            cookie=cookie.split(";")[0]
            assert json.loads(req("GET","/api/session",cookie=cookie)[1])["ok"]
            assert req("POST","/api/request",{"interest":"not an option","consent":True},cookie)[0]==400
            assert req("POST","/api/request",{"interest":"Старт","consent":True,"diagnosis":{"score":101,"scenarios":[]}},cookie)[0]==400
            assert req("POST","/api/request",{"interest":"Старт","consent":True,"diagnosis":{"score":81,"scenarios":["=evil"]}},cookie)[0]==400
            assert req("POST","/api/request",{"interest":"Старт","consent":True,"diagnosis":{"score":81,"scenarios":["supplier","invoice"]}},cookie)[0]==201
            good_case={"id":"kp","values":[[2500,2500],[0.5,1]],"effect":[12.5,25]}
            good_calc={"ops":[{"id":"supplier","values":[80,90,25,10,60,1800,40]}],"capex":120000,"opex":10000,"pkg":0}
            ask=lambda **k:req("POST","/api/request",{"interest":"Старт","consent":True,**k},cookie)[0]
            for wrong in ({**good_case,"id":"=evil"},{**good_case,"id":["kp"]},{**good_case,"values":[[1,1]]},{**good_case,"values":[["<b>",1],[1,1]]},{**good_case,"effect":[float("nan"),1]},"kp"):assert rejected(server.case_text,wrong),wrong
            for wrong in ({**good_calc,"ops":[]},{**good_calc,"ops":good_calc["ops"]*4},{**good_calc,"pkg":-1},{**good_calc,"capex":True},{**good_calc,"ops":[{"id":"supplier","values":[1]}]}):assert rejected(server.calc_text,wrong),wrong
            assert ask(case={"id":"=evil"})==400
            assert ask(case=good_case,calc=good_calc)==201
            assert req("GET","/private/leads.sqlite3")[0]==404
            assert req("GET","/api/leads")[0]==404
            # --- рабочее место сотрудника
            asked=lambda **k:req("POST","/api/request",{"interest":"Старт","consent":True,**k},cookie)[0]
            marks={k:1 for k in server.QUESTIONS}
            assert asked(timing="Завтра")==400 and asked(phone="<b>")==400 and asked(diagnosis={"score":50,"scenarios":["rfq"],"answers":{**marks,"data":5}})==400
            assert req("GET","/api/team/leads")[0]==401 and req("GET","/api/team/leads",cookie=cookie)[0]==401
            assert req("POST","/api/team/forget",{"id":1},cookie)[0]==401
            with server.connect(db) as c:server.add_staff(c,"anna","Анна Т.","synthetic-pass-1")
            for wrong in (("a!","Имя","synthetic-pass-1"),("boris","Имя","short")):
                try:server.add_staff(None,*wrong);raise AssertionError(wrong)
                except ValueError:pass
            assert req("POST","/api/team/login",{"login":"anna","password":"wrong"})[0]==401
            assert req("POST","/api/team/login",{"login":"nobody","password":"wrong"})[0]==401
            assert req("POST","/api/team/login",{"login":"anna","password":"synthetic-pass-1"},other_origin=True)[0]==403
            status,_,pass_=req("POST","/api/team/login",{"login":"anna","password":"synthetic-pass-1"})
            assert status==200 and pass_.startswith("ai_team=") and "HttpOnly" in pass_ and "SameSite=Strict" in pass_
            pass_=pass_.split(";")[0];box=lambda who=None:json.loads(req("GET","/api/team/leads",cookie=who or pass_)[1])
            # права: сотрудник видит свои и неназначенные, руководитель все
            with server.connect(db) as c:server.add_staff(c,"boss","Руководитель Р.","synthetic-pass-2",True);server.add_staff(c,"petr","Пётр П.","synthetic-pass-3")
            enter=lambda login,pw:req("POST","/api/team/login",{"login":login,"password":pw})[2].split(";")[0]
            boss,petr=enter("boss","synthetic-pass-2"),enter("petr","synthetic-pass-3")
            assert box(boss)["manager"] is True and box()["manager"] is False and box()["mail"] is False
            assert req("POST","/api/team/lead",{"id":1,"stage":"request","owner":"Пётр П."},boss)[0]==200
            assert len(box(boss)["leads"])==1 and len(box(petr)["leads"])==1 and box()["leads"]==[]
            assert req("POST","/api/team/touch",{"id":1,"channel":"Звонок","note":"чужая"},pass_)[0]==404 and req("POST","/api/team/forget",{"id":1},pass_)[0]==404
            assert req("POST","/api/team/mail",{"id":1,"subject":"x","text":"y","material":False},boss)[0]==403
            assert req("POST","/api/team/lead",{"id":1,"stage":"request","owner":""},boss)[0]==200
            data=box();lead1=data["leads"][0]
            assert data["me"]=="Анна Т." and lead1["stage"]=="request" and lead1["news"] is False and lead1["requests"]==2,lead1
            assert asked(timing="Позже",phone="+7 (000) 000-00-00",comment="Вопрос",diagnosis={"score":99,"scenarios":["rfq"],"answers":marks})==201
            lead1=box()["leads"][0];assert lead1["phone"]=="+7 (000) 000-00-00" and lead1["request"]["comment"]=="Вопрос" and lead1["request"]["score"]==50 and lead1["request"]["answers"]==marks and lead1["request"]["scenarios"]==["rfq"]
            do=lambda action,**k:req("POST","/api/team/"+action,{"id":1,**k},pass_)[0]
            assert do("lead",stage="hack")==400 and do("lead",stage="meeting",next_date="завтра")==400 and do("lead",stage="meeting",owner="Чужой")==400 and do("nothing")==404
            assert do("touch",channel="Голубь",note="x")==400 and do("touch",channel="Звонок",note="")==400
            assert do("touch",channel="Звонок",note="Договорились",next_date="2027-01-11")==200
            lead1=box()["leads"][0];assert lead1["stage"]=="contact" and lead1["owner"]=="Анна Т." and lead1["next_date"]=="2027-01-11" and lead1["touches"][0]["note"]=="Договорились"
            assert do("lead",stage="meeting",owner="Анна Т.",next_text="Встреча",next_date="2027-01-12")==200
            assert do("lead",stage="later",owner="",next_text="",next_date="")==200
            lead1=box()["leads"][0];assert lead1["top"]=="meeting" and lead1["stage"]=="later"
            assert ask()==201 and box()["leads"][0]["stage"]=="request" and box()["leads"][0]["top"]=="meeting"
            with sqlite3.connect(db) as c:c.execute("DELETE FROM requests WHERE id>2")
            s2,_,other=req("POST","/api/lead",{**lead,"email":"two@example.invalid","news":True,"from":{"source":"web<b>inar","campaign":7}})
            two=box()["leads"][0];assert s2==201 and two["news"] is True and two["from"]=={"source":"webbinar"} and two["stage"]=="new" and two["request"] is None,two
            assert req("POST","/api/team/unsubscribe",{"id":2},pass_)[0]==200 and box()["leads"][0]["news"] is False
            assert req("POST","/api/team/forget",{"id":2},pass_)[0]==200 and len(box()["leads"])==1 and req("POST","/api/team/forget",{"id":2},pass_)[0]==404
            assert not json.loads(req("GET","/api/session",cookie=other.split(";")[0])[1])["ok"]
            # повторная регистрация с той же почтой попадает в прежнюю карточку и не затирает её
            assert req("POST","/api/lead",{**lead,"email":"DEMO@example.invalid","name":"Другое имя"})[0]==201
            again=box()["leads"];assert len(again)==1 and again[0]["name"]=="Test" and again[0]["touches"][0]["channel"]=="Регистрация" and "Другое имя" in again[0]["touches"][0]["note"],again
            assert req("POST","/api/team/logout",{},pass_)[0]==200 and req("GET","/api/team/leads",cookie=pass_)[0]==401
            codes=[req("POST","/api/team/login",{"login":"anna","password":"x"})[0] for _ in range(12)];assert codes[-1]==429,codes
            assert req("POST","/api/logout",{},cookie)[0]==200
            assert not json.loads(req("GET","/api/session",cookie=cookie)[1])["ok"]
            with sqlite3.connect(db) as c:
                assert c.execute("select email,consent_version from leads").fetchall()==[("demo@example.invalid","test-v1")]
                assert c.execute("select interest,score,scenarios from requests").fetchall()==[("Старт",81,"supplier, invoice"),("Старт",None,"")]
                text,calc=c.execute("select case_text,calc_text from requests order by id desc").fetchone()
                assert text.startswith("Сравнение коммерческих предложений: 12,5–25 млн ₽") and "2 500 млн ₽ в год (изменено)" in text,text
                assert "Часов в месяц 44" in calc and "140 160 ₽" in calc,calc
            codes=[req("POST","/api/lead",{**lead,"consent":False})[0] for _ in range(25)]
            assert codes[0]==400 and codes[-1]==429,codes
            assert req("POST","/api/logout",{},cookie)[0]==200
            out=Path(d)/"export.csv"
            subprocess.run(["python3","server.py","--db",str(db),"export",str(out)],cwd=Path(__file__).resolve().parent,check=True)
            assert "demo@example.invalid" in out.read_text("utf-8-sig") and "(изменено)" in out.read_text("utf-8-sig")
            assert out.stat().st_mode & 0o777==0o600
            subprocess.run(["python3","server.py","--db",str(db),"delete","--id","1"],cwd=Path(__file__).resolve().parent,check=True)
            with sqlite3.connect(db) as c:
                assert c.execute("select count(*) from leads").fetchone()[0]==0
                assert c.execute("select count(*) from requests").fetchone()[0]==0
        finally:proc.terminate();proc.wait(timeout=3)
        p=port();demo=Path(d)/"no.sqlite3";proc=subprocess.Popen(["python3","server.py","--db",str(demo),"serve","--port",str(p)],cwd=Path(__file__).resolve().parent,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
        try:
            assert "Serving on" in proc.stdout.readline()
            c=http.client.HTTPConnection("127.0.0.1",p,timeout=3);c.request("POST","/api/lead",body="{}",headers={"Origin":f"http://127.0.0.1:{p}","Content-Type":"application/json"});r=c.getresponse();assert r.status==403;r.read();c.close()
            assert not demo.exists()
        finally:proc.terminate();proc.wait(timeout=3)
    # база прошлой версии дополняется без потери заявок
    with tempfile.TemporaryDirectory() as d:
        old=Path(d)/"old.sqlite3"
        with sqlite3.connect(old) as c:
            c.executescript("CREATE TABLE leads(id INTEGER PRIMARY KEY,created INTEGER NOT NULL,name TEXT NOT NULL,company TEXT NOT NULL,email TEXT NOT NULL,role TEXT NOT NULL,consent_version TEXT NOT NULL,contact_consent INTEGER NOT NULL);CREATE TABLE requests(id INTEGER PRIMARY KEY,lead_id INTEGER,created INTEGER NOT NULL,interest TEXT NOT NULL,consent_version TEXT NOT NULL,consent INTEGER NOT NULL);INSERT INTO leads VALUES(1,1,'A','B','a@example.invalid','HR','v',1),(2,1,'C','D','c@example.invalid','HR','v',1);INSERT INTO requests VALUES(1,1,1,'Мини','v',1);")
        server.init_db(old);server.init_db(old)
        with server.connect(old) as c:assert [(x["id"],x["stage"],x["requests"]) for x in server.team_leads(c)]==[(2,"new",0),(1,"request",1)]
    # объединение накопленных дублей и сравнение: до 30 компаний скрыто
    with tempfile.TemporaryDirectory() as d:
        db=Path(d)/"m.sqlite3";server.init_db(db)
        with server.connect(db) as c:
            for i,mail in enumerate(("a@example.invalid","A@example.invalid","b@example.invalid"),1):c.execute("INSERT INTO leads(id,created,name,company,email,role,consent_version,contact_consent,stage,top,owner) VALUES(?,1,'A',?,?,'HR','v',1,?,?,?)",(i,"К"+str(i),mail,"meeting" if i==2 else "new","meeting" if i==2 else "new","Анна" if i==1 else ""))
            c.execute("INSERT INTO requests(lead_id,created,interest,consent_version,consent) VALUES(2,1,'Старт','v',1)")
            assert server.merge(c)==1 and server.merge(c)==0
            rows={x["id"]:x for x in server.team_leads(c)};assert set(rows)=={1,3} and rows[1]["stage"]=="meeting" and rows[1]["owner"]=="Анна" and rows[1]["requests"]==1
            add=lambda i:(c.execute("INSERT INTO leads(id,created,name,company,email,role,consent_version,contact_consent) VALUES(?,1,'A',?,?,'HR','v',1)",(i,"Комп"+str(i),str(i)+"@example.invalid")),c.execute("INSERT INTO requests(lead_id,created,interest,consent_version,consent,score,answers) VALUES(?,1,'Старт','v',1,?,'{}')",(i,i)))
            for i in range(10,39):add(i)
            assert server.bench(c) is None
            add(39);assert server.bench(c)=={"n":30,"median":24}
    # очистка: удаляется только тот, с кем давно не было ни одного обращения
    with tempfile.TemporaryDirectory() as d:
        db=Path(d)/"p.sqlite3";server.init_db(db);now=int(time.time())
        with server.connect(db) as c:
            for i in (1,2,3):c.execute("INSERT INTO leads(id,created,name,company,email,role,consent_version,contact_consent) VALUES(?,1,'A','B','a@example.invalid','HR','v',1)",(i,))
            c.execute("INSERT INTO requests(lead_id,created,interest,consent_version,consent) VALUES(2,?,'Мини','v',1)",(now,));c.execute("INSERT INTO touches(lead_id,day,channel,note,author) VALUES(3,?,'Звонок','x','y')",(server.workday(0),))
        subprocess.run(["python3","server.py","--db",str(db),"purge","--days","90"],cwd=Path(__file__).resolve().parent,check=True,env={**os.environ,"PYTHONDONTWRITEBYTECODE":"1"})
        with server.connect(db) as c:assert [r[0] for r in c.execute("SELECT id FROM leads ORDER BY id")]==[2,3]
    print("PASS: live validation, consent, session, origin, persistence, no public data access, export and deletion; demo rejects collection.")
if __name__=="__main__":run()

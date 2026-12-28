import os,subprocess,tempfile,time,socket,http.client,json,sqlite3
from pathlib import Path

def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0));return s.getsockname()[1]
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
            assert req("GET","/private/leads.sqlite3")[0]==404
            assert req("GET","/api/leads")[0]==404
            assert req("POST","/api/logout",{},cookie)[0]==200
            assert not json.loads(req("GET","/api/session",cookie=cookie)[1])["ok"]
            with sqlite3.connect(db) as c:
                assert c.execute("select email,consent_version from leads").fetchall()==[("demo@example.invalid","test-v1")]
                assert c.execute("select interest,score,scenarios from requests").fetchall()==[("Старт",81,"supplier, invoice")]
            codes=[req("POST","/api/lead",{**lead,"consent":False})[0] for _ in range(25)]
            assert codes[0]==400 and codes[-1]==429,codes
            assert req("POST","/api/logout",{},cookie)[0]==200
            out=Path(d)/"export.csv"
            subprocess.run(["python3","server.py","--db",str(db),"export",str(out)],cwd=Path(__file__).resolve().parent,check=True)
            assert "demo@example.invalid" in out.read_text("utf-8-sig")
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
    print("PASS: live validation, consent, session, origin, persistence, no public data access, export and deletion; demo rejects collection.")
if __name__=="__main__":run()

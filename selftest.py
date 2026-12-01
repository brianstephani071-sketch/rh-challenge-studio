"""Smoke test of the deployed HTTP implementation, isolated from real players."""
import os, json, io, threading, time
from http.server import ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import qrcode
import qrcode.image.svg

def run(handler, rooms, lock, questions, avatars):
    class Quiet(handler):
        def log_message(self, fmt, *args): pass
    class TestServer(ThreadingHTTPServer):
        request_queue_size=64
    server=TestServer(('127.0.0.1',0),Quiet)
    base='http://127.0.0.1:'+str(server.server_port)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    start=time.monotonic()
    created=[]
    def expect(ok,msg):
        if not ok: raise RuntimeError(msg)
    def req(path, data=None, token=None, status=200, raw=False):
        headers={}
        if token: headers['X-Token']=token
        if data is not None: headers['Content-Type']='application/json'
        request=Request(base+path,data=None if data is None else json.dumps(data).encode(),headers=headers)
        try:
            response=urlopen(request,timeout=10)
        except HTTPError as err:
            response=err
        with response:
            payload=response.read()
            expect(response.code==status, f'{path.split("?")[0]}: HTTP {response.code}, expected {status}')
            return payload if raw else json.loads(payload)
    try:
        for path in ('/animateur','/jouer','/'):
            html=req(path,raw=True)
            expect(b'RH Challenge Studio' in html,'Page HTML absent')
        expect(len(req('/avatars'))==8,'Avatars incorrects')
        expect(req('/health')['ok'],'Health failed')
        req('/action',{'action':'create'},status=400)
        req('/action',{'action':'create','hostKey':'invalid'},status=400)
        key=os.environ.get('RH_HOST_KEY','')
        expect(bool(key),'Clé animateur non configurée')
        host=req('/action',{'action':'create','hostKey':key})
        code=host['code']; token=host['token']; created.append(code)
        expect(len(code)==6 and code.isdigit(),'Code invalide')
        def act(action, who=token, status=200, **extra):
            return req('/action',dict(action=action,code=code,token=who,**extra),status=status)
        def state(who=token):
            return req('/state?code='+code,token=who)
        qr=req('/qr?code='+code,raw=True)
        public=os.environ.get('RENDER_EXTERNAL_URL') or os.environ.get('PUBLIC_URL') or base
        expected=qrcode.make(public.rstrip('/')+'/jouer?join='+code,image_factory=qrcode.image.svg.SvgPathImage,box_size=10,border=4)
        buf=io.BytesIO();expected.save(buf)
        expect(qr==buf.getvalue(),'QR incorrect')
        expect(b'RH Challenge Studio' in req('/jouer?join='+code,raw=True),'Lien QR inaccessible')
        with ThreadPoolExecutor(max_workers=15) as pool:
            players=list(pool.map(lambda i:act('join',who='',name='Test '+str(i),avatar=avatars[i%8]['id']),range(15)))
            tokens=[p['token'] for p in players]
            expect(len(set(tokens))==15,'Jetons joueurs non uniques')
            expect(state()['count']==15,'Effectif incorrect')
            act('join',who='',status=400,name='Test 0',avatar=avatars[0]['id'])
            act('next',who=tokens[0],status=400)
            act('close',who=tokens[1],status=400)
            act('kick',who=tokens[2],status=400,name='Test 0')
            req('/state?code='+code,token='invalid',status=400)
            act('next')
            for i,q in enumerate(questions):
                s=state()
                expect(s['i']==i and s['phase']=='question','Question/phase incorrecte')
                expect('correct' not in s and 'rank' not in s,'Réponse révélée avant la fin')
                expect('correct' not in state(tokens[0]),'Réponse visible côté joueur')
                def vote(j):
                    return act('answer',who=tokens[j],i=i,choice=q[3] if j%3!=2 else (q[3]+1)%4)
                list(pool.map(vote,range(14)))
                expect(state()['answered']==14 and state()['phase']=='question','Clôture prématurée')
                act('answer',who=tokens[0],i=i,choice=q[3],status=400)
                vote(14)
                s=state()
                expect(s['phase']=='reveal' and s['answered']==15,'Clôture auto échouée')
                expect(s['correct']==q[3] and sum(s['votes'])==15,'Correction/votes incorrects')
                expect(len(s['rank'])==15,'Classement incomplet')
                act('next')
                if i==9:
                    expect(state()['phase']=='break','Transition manche 2 manquante')
                    act('next')
            end=state()
            expect(end['phase']=='end','Podium absent')
            expect(all(p['correct']==20 and 8000<=p['score']<=20000 for p in end['rank'][:10]),'Scores incorrects')
            expect(all(p['correct']==0 and p['score']==0 for p in end['rank'][10:]),'Scores incorrects')
        # Separate room: verify time-out with a silent participant.
        host2=req('/action',{'action':'create','hostKey':key}); c2=host2['code']; created.append(c2)
        req('/action',{'action':'join','code':c2,'name':'Silent','avatar':avatars[0]['id']})
        req('/action',{'action':'next','code':c2,'token':host2['token']})
        with lock: rooms[c2]['deadline']=time.time()-1
        expect(req('/state?code='+c2,token=host2['token'])['phase']=='reveal','Fin chrono échouée')
        print('RH_SELFTEST PASS: 15 joueurs, 20 questions, 300 votes, 20 corrections, 2 manches, podium, timeout, QR, 3 routes, droits animateur, 8 avatars; %.2fs' % (time.monotonic()-start),flush=True)
    finally:
        with lock:
            for c in created: rooms.pop(c,None)
        server.shutdown();server.server_close();thread.join(timeout=3)

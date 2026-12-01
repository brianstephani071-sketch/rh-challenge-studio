import json, os, time, secrets, threading, io, re
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
import qrcode
import qrcode.image.svg
ROOT=Path(__file__).parent
Q=json.loads((ROOT/'q.json').read_text()); AV=json.loads((ROOT/'avatars.json').read_text()); TIMES=[24,30,42,58]
rooms={}; lock=threading.RLock()
class Problem(Exception): pass
def check(ok,msg):
 if not ok: raise Problem(msg)
def secret(): return secrets.token_urlsafe(24)
def cleanup():
 for c,r in list(rooms.items()):
  if time.time()-r['updated']>14400: del rooms[c]
def create():
 cleanup(); check(len(rooms)<100,'Trop de parties ouvertes. Réessayez plus tard.')
 c=str(secrets.randbelow(900000)+100000)
 while c in rooms: c=str(secrets.randbelow(900000)+100000)
 r={'host':secret(),'players':{},'phase':'lobby','i':-1,'deadline':0,'updated':time.time()}; rooms[c]=r
 return {'code':c,'token':r['host']}
def room(c):
 cleanup(); check(c in rooms,'Partie introuvable ou expirée.'); return rooms[c]
def tick(r):
 if r['phase']=='question' and time.time()>=r['deadline']: r['phase']='reveal'
def rank(r):
 return sorted([{'name':p['name'],'avatar':p['avatar'],'score':p['score'],'correct':p['correct']} for p in r['players'].values()],key=lambda p:(-p['score'],-p['correct'],p['name'].casefold()))
def state(c,t=''):
 r=room(c); tick(r); ph=r['phase']; i=r['i']; host=t==r['host']; player=r['players'].get(t); check(host or player is not None,'Session non autorisée.'); r['updated']=time.time()
 s={'code':c,'phase':ph,'i':i,'total':len(Q),'count':len(r['players']),'deadline':r['deadline'],'now':time.time(),'answered':sum(i in p['answers'] for p in r['players'].values()),'host':host,'players':[{'name':p['name'],'avatar':p['avatar']} for p in r['players'].values()]}
 if ph in ('question','reveal'):
  q=Q[i]; s['q']=q[:3]
  if ph=='reveal': s['correct']=q[3]; s['explanation']=q[4]; s['rank']=rank(r); s['votes']=[sum(p['answers'].get(i,{}).get('choice')==j for p in r['players'].values()) for j in range(4)]
 if ph in ('lobby','break','end'): s['rank']=rank(r)
 if player: s['me']={'name':player['name'],'avatar':player['avatar'],'answer':player['answers'].get(i,{}).get('choice'),'score':player['score'] if ph!='question' else None}
 return s
def action(d):
 a=d.get('action'); c=str(d.get('code','')); t=d.get('token','')
 if a=='create':
  key=os.environ.get('RH_HOST_KEY',''); supplied=d.get('hostKey','')
  check(bool(key) and isinstance(supplied,str) and secrets.compare_digest(key,supplied),'Accès animateur privé.')
  return create()
 r=room(c); tick(r)
 if a=='join':
  check(r['phase']=='lobby','La partie a déjà commencé.'); check(len(r['players'])<100,'Partie complète.'); name=str(d.get('name','')).strip(); av=d.get('avatar'); check(1<=len(name)<=28,'Pseudo : 1 à 28 caractères.'); check(av in [x['id'] for x in AV],'Choisissez un personnage.'); check(not any(p['name'].casefold()==name.casefold() for p in r['players'].values()),'Ce pseudo est déjà utilisé.'); t=secret(); r['players'][t]={'name':name,'avatar':av,'score':0,'correct':0,'answers':{}}; r['updated']=time.time(); return {'code':c,'token':t}
 if a=='answer':
  p=r['players'].get(t); check(p is not None,'Session non autorisée.'); check(r['phase']=='question','Les votes sont fermés.'); i=r['i']; check(d.get('i')==i,'Question expirée.'); check(i not in p['answers'],'Réponse déjà enregistrée.'); choice=d.get('choice'); check(type(choice)==int and 0<=choice<=3,'Réponse invalide.'); now=time.time(); check(now<r['deadline'],'Temps écoulé.'); ok=choice==Q[i][3]; pts=400+round(600*max(0,min(1,(r['deadline']-now)/TIMES[i//5]))) if ok else 0; p['answers'][i]={'choice':choice,'points':pts}; p['score']+=pts; p['correct']+=int(ok); r['updated']=now
  if all(i in p['answers'] for p in r['players'].values()): r['phase']='reveal'
  return {'ok':True}
 check(t==r['host'],'Réservé à l’animateur.'); ph=r['phase']
 if a=='kick':
  check(ph=='lobby','Retrait possible avant le lancement.'); name=d.get('name'); target=next((k for k,p in r['players'].items() if p['name']==name),None); check(target is not None,'Participant introuvable.'); del r['players'][target]
 elif a=='next':
  if ph=='lobby': check(bool(r['players']),'Attendez au moins un participant.'); r['i']=0
  elif ph=='reveal':
   if r['i']==19: r['phase']='end'; return {'ok':True}
   if r['i']==9: r['phase']='break'; return {'ok':True}
   r['i']+=1
  elif ph=='break': r['i']=10
  else: raise Problem('Action impossible maintenant.')
  r['phase']='question'; r['deadline']=time.time()+TIMES[r['i']//5]
 elif a=='close': check(ph=='question','Aucun vote ouvert.'); r['phase']='reveal'
 else: raise Problem('Action inconnue.')
 r['updated']=time.time(); return {'ok':True}
class Handler(BaseHTTPRequestHandler):
 def send(self,data,typ='application/json',status=200):
  if typ=='application/json': data=json.dumps(data,ensure_ascii=False).encode()
  self.send_response(status); self.send_header('Content-Type',typ); self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
 def do_HEAD(self):
  self.send_response(200 if urlparse(self.path).path in ('/','/jouer','/animateur','/health') else 404); self.end_headers()
 def do_GET(self):
  u=urlparse(self.path); args=parse_qs(u.query)
  try:
   if u.path in ('/','/jouer','/animateur'): return self.send((ROOT/'index.html').read_bytes(),'text/html; charset=utf-8')
   if u.path=='/avatars': return self.send(AV)
   if u.path=='/health': return self.send({'ok':True})
   if u.path=='/state':
    with lock: s=state(args.get('code',[''])[0],self.headers.get('X-Token',''))
    return self.send(s)
   if u.path=='/qr':
    c=args.get('code',[''])[0]; check(bool(re.fullmatch(r'\d{6}',c)),'Code invalide.')
    with lock: room(c)
    base=os.environ.get('RENDER_EXTERNAL_URL') or os.environ.get('PUBLIC_URL') or 'http://'+self.headers.get('Host','localhost:8000'); img=qrcode.make(base.rstrip('/')+'/jouer?join='+c,image_factory=qrcode.image.svg.SvgPathImage,box_size=10,border=4); b=io.BytesIO(); img.save(b); return self.send(b.getvalue(),'image/svg+xml')
   return self.send({'error':'Introuvable'},status=404)
  except Problem as e: self.send({'error':str(e)},status=400)
 def do_POST(self):
  try:
   check(self.path=='/action','Introuvable.'); size=int(self.headers.get('Content-Length','0')); check(0<size<=8192,'Requête invalide.'); d=json.loads(self.rfile.read(size)); check(isinstance(d,dict),'Requête invalide.')
   with lock: result=action(d)
   self.send(result)
  except (Problem,ValueError,TypeError) as e: self.send({'error':str(e)},status=400)
class LiveServer(ThreadingHTTPServer):
 request_queue_size=128
 daemon_threads=True
if __name__=='__main__':
 from selftest import run
 run(Handler,rooms,lock,Q,AV)
 LiveServer(('0.0.0.0',int(os.getenv('PORT','8000'))),Handler).serve_forever()

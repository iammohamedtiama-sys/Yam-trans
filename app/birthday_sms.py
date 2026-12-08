"""Opt-in automatic birthday SMS; durable daily deduplication, no blind retries."""
import asyncio, hashlib, re
from datetime import datetime, timedelta
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from .permissions import allowed
from .transport import lock_company

class BirthdaySettings(BaseModel):
    enabled:bool=False
    template:str=Field(default='Joyeux anniversaire {nom} ! Toute l’équipe {societe} vous souhaite une excellente journée.',min_length=5,max_length=350)
    hour:int=Field(default=9,ge=0,le=23)

class Consent(BaseModel):
    enabled:bool

def install(app,env):
    E,C=env['EntityV3'],env['Company'];session,auth,now=env['db_session'],env['read_token'],env['utcnow']
    def rows(db,cid,kind):return list(db.scalars(select(E).where(E.company_id==cid,E.entity_type==kind,E.deleted.is_(False))).all())
    def access(db,token,write=False):
        if write:lock_company(db,C,token.get('cid'))
        c,u=env['resolve_company_user'](token,db)
        if not allowed(u,'notifications.manage'):raise HTTPException(403,'Gestion des notifications requise')
        return c,u
    def settings(c):return BirthdaySettings.model_validate((c.settings or {}).get('birthdaySms') or {})
    def public(db,c):
        clients=[{'id':r.entity_id,'name':r.payload.get('name',''),'phone':r.payload.get('phone',''),'birthDate':r.payload.get('birthDate',''),'consent':r.payload.get('birthdaySmsConsent') is True} for r in rows(db,c.id,'ticket_customers') if r.payload.get('birthDate') and r.payload.get('phone')]
        logs=[{k:r.payload.get(k) for k in ('name','day','status','detail')} for r in rows(db,c.id,'birthday_sms_jobs')]
        return {'settings':settings(c).model_dump(),'clients':clients,'logs':sorted(logs,key=lambda x:x['day'],reverse=True)[:100]}
    @app.get('/api/v2/management/birthday-sms')
    def read(token=Depends(auth),db=Depends(session)):
        c,u=access(db,token);return public(db,c)
    @app.put('/api/v2/management/birthday-sms')
    def configure(req:BirthdaySettings,token=Depends(auth),db=Depends(session)):
        c,u=access(db,token,True)
        msg=(c.settings or {}).get('messaging',{})
        if req.enabled and (not (c.settings or {}).get('features',{}).get('sms') or not msg.get('ikoddiGroupId') or not msg.get('ikoddiApiKey')):
            raise HTTPException(422,'Configurez et activez le canal SMS avant l’automatisation')
        c.settings={**(c.settings or {}),'birthdaySms':req.model_dump()};db.commit();return public(db,c)
    @app.put('/api/v2/management/birthday-sms/clients/{ident}')
    def consent(ident:str,req:Consent,token=Depends(auth),db=Depends(session)):
        c,u=access(db,token,True);r=db.get(E,{'company_id':c.id,'entity_type':'ticket_customers','entity_id':ident})
        if not r or r.deleted:raise HTTPException(404,'Client introuvable')
        r.payload={**r.payload,'birthdaySmsConsent':req.enabled,'birthdaySmsConsentAt':now().isoformat(),'birthdaySmsConsentBy':u.id};r.version+=1;r.updated_at=now();db.commit();return public(db,c)
    def run_once():
        with env['SessionLocal']() as db:
            ids=[c.id for c in db.scalars(select(C).where(C.active.is_(True))).all()]
        for cid in ids:
            with env['SessionLocal']() as db:
                lock_company(db,C,cid);c=db.get(C,cid);cfg=settings(c);at=now()
                st=c.settings or {};msg=st.get('messaging',{})
                if not cfg.enabled or at.hour<cfg.hour or not st.get('features',{}).get('sms') or not msg.get('ikoddiGroupId') or not msg.get('ikoddiApiKey'):continue
                jobs=[]
                for r in rows(db,cid,'ticket_customers'):
                    p=r.payload;phone=re.sub(r'\D','',str(p.get('phone') or ''))
                    if len(phone)==8:phone='226'+phone
                    if p.get('birthdaySmsConsent') is not True or p.get('active') is False or str(p.get('birthDate') or '')[5:]!=at.strftime('%m-%d') or len(phone)<8:continue
                    ident=hashlib.sha256((at.date().isoformat()+':'+phone).encode()).hexdigest()
                    if db.get(E,{'company_id':cid,'entity_type':'birthday_sms_jobs','entity_id':ident}):continue
                    body=cfg.template.replace('{nom}',str(p.get('name') or '')).replace('{societe}',c.name)
                    job={'id':ident,'name':p.get('name',''),'day':at.date().isoformat(),'status':'En cours','phone':phone,'message':body,'createdAt':at.isoformat()}
                    db.add(E(company_id=cid,entity_type='birthday_sms_jobs',entity_id=ident,payload=job,version=1,updated_at=at,deleted=False));db.flush();jobs.append(job)
                    if len(jobs)>=20:break
                db.commit()
                for job in jobs:
                    status='À vérifier';detail='Réponse fournisseur incertaine'
                    try:
                        base=str(msg.get('ikoddiBaseUrl') or 'https://api.ikoddi.com').rstrip('/')
                        if not base.startswith('https://'):raise ValueError('URL SMS non sécurisée')
                        http,reply=env['_http_json'](base+'/api/v1/groups/'+str(msg['ikoddiGroupId'])+'/sms',{'sentTo':[job['phone']],'message':job['message'],'from':msg.get('ikoddiSenderId') or 'YAMTRANS','smsBroadCast':'birthday-'+job['id'][:20],'countryStringCode':'BF','countryNumberCode':'226','messageType':'sms'},{'x-api-key':msg['ikoddiApiKey']})
                        status='Envoyé' if 200<=http<300 else 'À vérifier';detail='HTTP '+str(http)
                    except Exception:pass
                    lock_company(db,C,cid);row=db.get(E,{'company_id':cid,'entity_type':'birthday_sms_jobs','entity_id':job['id']});row.payload={**row.payload,'status':status,'detail':detail};row.version+=1;row.updated_at=now();db.commit()
    async def loop():
        while True:
            try:await asyncio.to_thread(run_once)
            except Exception:
                import logging
                logging.getLogger(__name__).exception('Birthday SMS scheduler failed')
            await asyncio.sleep(60)
    @app.on_event('startup')
    async def start():app.state.birthday_sms_task=asyncio.create_task(loop())
    @app.on_event('shutdown')
    async def stop():
        task=getattr(app.state,'birthday_sms_task',None)
        if task:task.cancel()
    env['birthday_sms_run_once']=run_once

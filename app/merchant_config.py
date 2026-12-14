"""Private, versioned per-company merchant credentials; never exposed by sync."""
import os, hashlib, base64, json, uuid
from typing import Literal
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from cryptography.fernet import Fernet, InvalidToken
from . import yengapay
from .transport import lock_company
from .permissions import allowed

class MerchantRequest(BaseModel):
    groupId:str=Field(min_length=1,max_length=120,pattern=r'^[A-Za-z0-9_-]+$')
    projectId:str=Field(min_length=1,max_length=120,pattern=r'^[A-Za-z0-9_-]+$')
    apiKey:str=Field(default='',max_length=512)
    mode:Literal['sandbox','production']='sandbox'
    enabled:bool=False
    directEnabled:bool=False

def cipher():
    secret=os.getenv('YENGAPAY_CONFIG_KEY') or os.getenv('TOKEN_SECRET') or os.getenv('SYNC_API_KEY')
    if not secret or len(secret)<24 or secret=='CHANGE-ME-NOW':
        raise HTTPException(503,'Configurez une clé serveur YENGAPAY_CONFIG_KEY stable avant de stocker les identifiants')
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('yam-yenga-v1:'+secret).encode()).digest()))

def merchant(db,E,c,version=None):
    if version=='legacy':
        return None
    ref=version or (c.settings or {}).get('yengaMerchantRef')
    if not ref:
        # Legacy environment credentials belong only to the explicitly selected passenger company.
        if c.code==os.getenv('PASSENGER_COMPANY_CODE',os.getenv('DEFAULT_COMPANY_CODE','YAMTRANS')).upper():return None
        return {}
    row=db.get(E,{'company_id':c.id,'entity_type':'merchant_secrets','entity_id':ref})
    if not row or row.deleted:raise HTTPException(503,'Configuration YengaPay introuvable')
    try:return json.loads(cipher().decrypt(row.payload['encrypted'].encode()))
    except (InvalidToken,KeyError,ValueError):raise HTTPException(503,'Identifiants YengaPay non lisibles avec la clé serveur actuelle') from None

def install(app,env):
    E,C=env['EntityV3'],env['Company']; session,auth,now=env['db_session'],env['read_token'],env['utcnow']
    def access(db,token,write=False):
        if write:lock_company(db,C,token.get('cid'))
        c,u=env['resolve_company_user'](token,db)
        if not allowed(u,'settings.manage'):raise HTTPException(403,'Configuration réservée à l’administrateur')
        return c,u
    def safe(db,c):
        cfg=merchant(db,E,c)
        if cfg is None:return {'source':'environment','configured':yengapay.configured(),'mode':yengapay.mode(),'enabled':True,'directEnabled':bool((c.settings or {}).get('yengaDirectEnabled')),'groupId':'','projectId':'','hasKey':yengapay.configured()}
        return {'source':'company','configured':bool(cfg.get('apiKey')),'mode':'sandbox' if 'sandbox' in cfg.get('base','') else 'production','enabled':bool((c.settings or {}).get('yengaEnabled')),'directEnabled':bool((c.settings or {}).get('yengaDirectEnabled')),'groupId':cfg.get('groupId',''),'projectId':cfg.get('projectId',''),'hasKey':bool(cfg.get('apiKey'))}
    @app.get('/api/v2/admin/yengapay')
    def read(token=Depends(auth),db=Depends(session)):
        c,u=access(db,token);return safe(db,c)
    @app.put('/api/v2/admin/yengapay')
    def save(req:MerchantRequest,token=Depends(auth),db=Depends(session)):
        c,u=access(db,token,True);old=merchant(db,E,c) or {}
        same=old.get('groupId')==req.groupId and old.get('projectId')==req.projectId and ('sandbox' in old.get('base',''))==(req.mode=='sandbox')
        key=req.apiKey.strip() or (old.get('apiKey','') if same else '')
        if not key:raise HTTPException(422,'Saisissez la clé API du projet')
        cfg={'groupId':req.groupId,'projectId':req.projectId,'apiKey':key,'base':'https://api.sandbox.yengapay.com/api/v1' if req.mode=='sandbox' else 'https://api.yengapay.com/api/v1'}
        if req.enabled:
            with yengapay.merchant_scope(cfg):yengapay.test_connection()
        ident=str(uuid.uuid4());encrypted=cipher().encrypt(json.dumps(cfg).encode()).decode()
        db.add(E(company_id=c.id,entity_type='merchant_secrets',entity_id=ident,payload={'encrypted':encrypted,'createdBy':u.id},version=1,updated_at=now(),deleted=False))
        c.settings={**(c.settings or {}),'yengaMerchantRef':ident,'yengaEnabled':req.enabled,'yengaDirectEnabled':req.directEnabled and req.enabled};db.commit();return safe(db,c)
    @app.post('/api/v2/admin/yengapay/test')
    def test(token=Depends(auth),db=Depends(session)):
        c,u=access(db,token)
        with yengapay.merchant_scope(merchant(db,E,c)):yengapay.test_connection()
        return {'ok':True,'message':'Projet YengaPay accessible ; aucune transaction créée'}

    @app.put('/api/v2/admin/yengapay/wallet-pilot')
    def wallet_option(enabled:bool,token=Depends(auth),db=Depends(session)):
        c,u=access(db,token,True)
        if enabled:
            with yengapay.merchant_scope(merchant(db,E,c)):
                if os.getenv('YAMPASS_ENABLE')!='1' or yengapay.mode()!='sandbox' or not yengapay.configured() or ((c.settings or {}).get('yengaMerchantRef') and not (c.settings or {}).get('yengaEnabled')):
                    raise HTTPException(422,'Le pilote requiert un compte sandbox actif et YAMPASS_ENABLE=1 sur le serveur')
        c.settings={**(c.settings or {}),'features':{**(c.settings or {}).get('features',{}),'yamPass':enabled}};db.commit();return {'enabled':enabled}

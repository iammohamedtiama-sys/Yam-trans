"""Isolated traveller accounts and server-priced YengaPay bookings."""
import hashlib
import hmac
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from fastapi import Depends, Header, HTTPException
from pydantic import BaseModel, Field
from typing import Literal
from urllib.parse import urlsplit
from sqlalchemy import select
from . import yengapay
from .merchant_config import merchant
from .journey import journey_stops, canonical_segment
from .transport import active, overlap, bus_seats, route_fare, lock_company, ConfirmRequest

class Credentials(BaseModel):
    email:str=Field(min_length=5,max_length=200)
    password:str=Field(min_length=10,max_length=200)
    name:str=Field(default='',max_length=120)
    phone:str=Field(default='',max_length=30)

class Booking(BaseModel):
    id:str=Field(pattern=r'^[a-zA-Z0-9-]{16,80}$')
    tripId:str=Field(max_length=120)
    seat:str=Field(max_length=20)
    boardingPoint:str=Field(max_length=160)
    dropPoint:str=Field(max_length=160)
    passengerName:str=Field(min_length=2,max_length=120)
    phone:str=Field(min_length=8,max_length=30)
    passengerCategory:str=Field(default='adult',pattern='^(adult|child)


class DirectPaymentAction(BaseModel):
    action:Literal['otp','pay']
    operatorCode:str=Field(max_length=20)
    phone:str=Field(max_length=20)
    expectedTotal:int=Field(strict=True,ge=1)
    otp:str=Field(default='',max_length=10)

class WalletTopup(BaseModel):
    id:str=Field(pattern=r'^[a-zA-Z0-9-]{16,80}$')
    amount:int=Field(ge=100,le=50000,strict=True)

class WalletBooking(Booking):
    password:str=Field(min_length=10,max_length=200)

class CardSetup(BaseModel):
    password:str=Field(min_length=10,max_length=200)
    pin:str=Field(pattern=r'^\d{6}$')

class CardLink(BaseModel):
    pairingCode:str=Field(min_length=16,max_length=100)
    tag:str=Field(min_length=4,max_length=100,pattern=r'^[A-Za-z0-9:_-]+$')

class CardProof(BaseModel):
    cardCode:str=Field(min_length=4,max_length=100)
    pin:str=Field(pattern=r'^\d{6}$')

class CounterTopup(CardProof):
    id:str=Field(pattern=r'^[a-zA-Z0-9-]{16,80}$')
    amount:int=Field(ge=100,le=50000,strict=True)
    paymentMethod:Literal['Espèces','Mobile Money']
    reference:str=Field(min_length=3,max_length=100)

class CounterWalletBooking(Booking,CardProof):
    pass

class LoyaltySettings(BaseModel):
    enabled:bool=False
    pointsPer1000:int=Field(default=1,ge=0,le=1000)
    valuePerPoint:int=Field(default=10,ge=1,le=1000)

class LoyaltyRedeem(BaseModel):
    id:str=Field(pattern=r'^[a-zA-Z0-9-]{16,80}$')
    points:int=Field(gt=0,le=1000000,strict=True)
    password:str=Field(min_length=10,max_length=200)

class Traveller(BaseModel):
    id:str=Field(pattern=r'^[a-zA-Z0-9-]{8,80}$')
    name:str=Field(min_length=2,max_length=120)
    phone:str=Field(default='',max_length=30)
    birthDate:str=Field(default='',max_length=10)

class ProfileEdit(BaseModel):
    name:str=Field(min_length=2,max_length=120)
    phone:str=Field(min_length=8,max_length=30)

class PasswordEdit(BaseModel):
    currentPassword:str=Field(min_length=10,max_length=200)
    newPassword:str=Field(min_length=10,max_length=200)

class Favourite(BaseModel):
    origin:str=Field(min_length=1,max_length=160)
    destination:str=Field(min_length=1,max_length=160)

class ServiceRequest(BaseModel):
    id:str=Field(pattern=r'^[a-zA-Z0-9-]{16,80}$')
    orderId:str=Field(default='',max_length=80)
    kind:Literal['Modification','Annulation / remboursement','Bagages','Assistance','Autre']
    message:str=Field(min_length=8,max_length=1500)

class RequestReply(BaseModel):
    status:Literal['Reçue','En traitement','Clôturée']
    reply:str=Field(min_length=3,max_length=1500)

def install(app,env):
    Entity,Company=env['EntityV3'],env['Company']; session=env['db_session']; now=env['utcnow']
    def rows(db,cid,kind):
        return [dict(x.payload) for x in db.scalars(select(Entity).where(Entity.company_id==cid,Entity.entity_type==kind,Entity.deleted.is_(False))).all()]
    def get(db,cid,kind,key):
        r=db.get(Entity,{'company_id':cid,'entity_type':kind,'entity_id':key})
        if not r or r.deleted:raise HTTPException(404,'Élément introuvable')
        return dict(r.payload)
    def put(db,cid,kind,item):
        item=dict(item);key=item['id'];r=db.get(Entity,{'company_id':cid,'entity_type':kind,'entity_id':key}); version=(r.version+1) if r else 1
        item.update(companyId=cid,_serverVersion=version,_serverUpdatedAt=now().isoformat())
        if r:r.payload=item;r.version=version;r.updated_at=now()
        else:db.add(Entity(company_id=cid,entity_type=kind,entity_id=key,payload=item,version=version,updated_at=now(),deleted=False))
        db.flush();return item
    def company(db,write=False):
        c=db.scalar(select(Company).where(Company.code==os.getenv('PASSENGER_COMPANY_CODE',env['DEFAULT_COMPANY_CODE']).upper()))
        if not c or not c.active:raise HTTPException(503,'Le service de la compagnie est indisponible pour le moment')
        if write:lock_company(db,Company,c.id)
        return c
    def provider(db,c,method,*args,version=None):
        with yengapay.merchant_scope(merchant(db,Entity,c,version)):
            return getattr(yengapay,method)(*args)
    def payment_enabled(db,c):
        return (not (c.settings or {}).get('yengaMerchantRef') or bool((c.settings or {}).get('yengaEnabled'))) and provider(db,c,'configured')
    def wallet_enabled(c,db):
        # Pilot only: never enable a real-money wallet by changing a UI switch.
        return (os.getenv('YAMPASS_ENABLE')=='1' and
                provider(db,c,'mode')=='sandbox' and
                bool((c.settings or {}).get('features',{}).get('yamPass')) and payment_enabled(db,c))
    def require_wallet(c,db):
        if not wallet_enabled(c,db):raise HTTPException(503,'YAM PASS est en phase de test et n’est pas activé pour cette compagnie.')
    def wallet_view(db,c,a):
        entries=[x for x in rows(db,c.id,'passenger_wallet_entries') if x.get('accountId')==a['id']]
        topups=[x for x in rows(db,c.id,'passenger_wallet_topups') if x.get('accountId')==a['id']]
        return {'balance':sum(x['delta'] for x in entries),'currency':'XOF',
                'entries':[{k:x.get(k) for k in ('id','delta','kind','createdAt','reference')} for x in sorted(entries,key=lambda x:x['createdAt'],reverse=True)[:100]],
                'topups':[{k:x.get(k) for k in ('id','amount','status','checkoutUrl','createdAt')} for x in sorted(topups,key=lambda x:x['createdAt'],reverse=True)[:50]]}
    def wallet_password(db,c,a,password):
        key='wallet-'+a['id']
        try:limit=get(db,c.id,'passenger_login_limits',key)
        except HTTPException:limit={'id':key,'failures':0,'until':now().isoformat()}
        if limit['until']>now().isoformat() and limit['failures']>=5:raise HTTPException(429,'Trop de tentatives. Réessayez dans quinze minutes.')
        digest=hashlib.pbkdf2_hmac('sha256',password.encode(),a['salt'].encode(),210000).hex()
        if not hmac.compare_digest(digest,a['passwordHash']):
            put(db,c.id,'passenger_login_limits',{'id':key,'failures':(limit['failures'] if limit['until']>now().isoformat() else 0)+1,'until':(now()+timedelta(minutes=15)).isoformat()})
            db.commit();raise HTTPException(403,'Mot de passe incorrect')
        put(db,c.id,'passenger_login_limits',{'id':key,'failures':0,'until':now().isoformat()})
    def loyalty_policy(c):return LoyaltySettings.model_validate((c.settings or {}).get('passengerLoyalty') or {})
    def loyalty_state(db,c,a):
        entries=[x for x in rows(db,c.id,'passenger_loyalty_entries') if x.get('accountId')==a['id']]
        return {'points':sum(x.get('pointsDelta',0) for x in entries),'credit':sum(x.get('creditDelta',0) for x in entries),'policy':loyalty_policy(c).model_dump(),'entries':sorted(entries,key=lambda x:x['createdAt'],reverse=True)[:100]}
    def loyalty_earn(db,c,a,order):
        cfg=loyalty_policy(c)
        if not cfg.enabled or not order.get('ticketId') or order.get('loyaltyPayment'):return
        points=int(order['amount']*cfg.pointsPer1000//1000);ident='earn-'+order['id']
        if not points or db.get(Entity,{'company_id':c.id,'entity_type':'passenger_loyalty_entries','entity_id':ident}):return
        put(db,c.id,'passenger_loyalty_entries',{'id':ident,'accountId':a['id'],'pointsDelta':points,'creditDelta':0,'kind':'Voyage payé','reference':order['pnr'],'createdAt':now().isoformat()})
    def card_for(db,c,a):
        return next((x for x in rows(db,c.id,'passenger_wallet_cards') if x.get('accountId')==a['id'] and x.get('active')),None)
    def card_public(card):
        return {k:card.get(k) for k in ('code','active','tagLinked','createdAt','pairingCode','pairingExpiresAt')} if card else None
    def staff_card_account(db,c,req):
        code=req.cardCode.strip().upper()
        card=next((x for x in rows(db,c.id,'passenger_wallet_cards') if x.get('active') and code in {x.get('code'),x.get('tag')}),None)
        if not card:raise HTTPException(404,'Carte introuvable ou bloquée')
        ident='pin-'+card['id']
        try:limit=get(db,c.id,'passenger_login_limits',ident)
        except HTTPException:limit={'id':ident,'failures':0,'until':now().isoformat()}
        if limit['until']>now().isoformat() and limit['failures']>=5:raise HTTPException(429,'Carte temporairement bloquée après cinq tentatives')
        digest=hashlib.pbkdf2_hmac('sha256',req.pin.encode(),card['pinSalt'].encode(),210000).hex()
        if not hmac.compare_digest(digest,card['pinHash']):
            put(db,c.id,'passenger_login_limits',{'id':ident,'failures':(limit['failures'] if limit['until']>now().isoformat() else 0)+1,'until':(now()+timedelta(minutes=15)).isoformat()});db.commit();raise HTTPException(403,'Code PIN incorrect')
        put(db,c.id,'passenger_login_limits',{'id':ident,'failures':0,'until':now().isoformat()})
        return get(db,c.id,'passenger_accounts',card['accountId'])
    def wallet_staff(db,token):
        from .permissions import allowed
        lock_company(db,Company,token.get('cid'));c,u=env['resolve_company_user'](token,db);require_wallet(c,db)
        if not allowed(u,'tickets.payment'):raise HTTPException(403,'Droits de paiement Tickets requis')
        return c,u
    def profile(a):return {k:a.get(k,'') for k in ('id','name','email','phone')}
    def account(db,c,authorization):
        raw=authorization.removeprefix('Bearer ')
        if not raw or raw==authorization:raise HTTPException(401,'Connectez-vous pour retrouver vos billets')
        try:s=get(db,c.id,'passenger_sessions',hashlib.sha256(raw.encode()).hexdigest())
        except HTTPException:raise HTTPException(401,'Session expirée') from None
        if s.get('revoked') or s['expiresAt']<now().isoformat():raise HTTPException(401,'Session expirée')
        return get(db,c.id,'passenger_accounts',s['accountId'])
    def new_session(db,c,a):
        token=secrets.token_urlsafe(40)
        put(db,c.id,'passenger_sessions',{'id':hashlib.sha256(token.encode()).hexdigest(),'accountId':a['id'],'expiresAt':(now()+timedelta(days=30)).isoformat()})
        db.commit();return {'token':token,'profile':profile(a)}
    def public_order(db,c,o):
        safe={k:o.get(k) for k in ('id','amount','status','tripId','seat','boardingPoint','dropPoint','departureAt','passengerName','phone','expiresAt','checkoutUrl','message','passengerCategory','createdAt')}
        if o.get('direct'):
            safe['direct']={k:o['direct'].get(k) for k in ('operators','phase','expiresAt','operatorCode')}
        if o.get('ticketId'):
            t=get(db,c.id,'tickets',o['ticketId']);safe['ticket']={k:t.get(k) for k in ('id','pnr','passengerName','phone','seat','seatClass','boardingPoint','dropPoint','departureAt','fare','paid','status','boarded','busLabel')}
        if safe.get('ticket'):
            for k in ('seat','boardingPoint','dropPoint','departureAt'):safe[k]=safe['ticket'].get(k) or safe.get(k)
            safe['tripId']=t.get('tripId') or safe['tripId']
        tr=next((t for t in rows(db,c.id,'ticket_trips') if t['id']==safe['tripId']),{})
        safe['tripStatus']=tr.get('status','')
        safe['stops']=safe_stops(tr)
        share=next((share for share in rows(db,c.id,'trip_shares') if share.get('active') and share.get('tripId')==safe['tripId']),None)
        if share and o.get('ticketId') and safe['ticket'].get('status') not in {'Annulé','Remboursé'}:
            safe['trackingUrl']=env['PUBLIC_BASE_URL']+'/voyage/'+share['token']
        return safe
    def departure(tr):
        try:d=datetime.fromisoformat(str(tr['departureAt']).replace('Z','+00:00'));return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d
        except (ValueError,KeyError):raise HTTPException(422,'Date du départ à vérifier') from None
    def quote_trip(db,c,tr,segment):
        if not (c.settings or {}).get('modules',{}).get('tickets'):raise HTTPException(503,'La compagnie n’a pas encore ouvert la réservation de billets')
        if tr.get('status') not in {'Publié','Planifié','Opérations','Ouvert à la vente','Embarquement'} or departure(tr)<=now():raise HTTPException(409,'Ce départ est fermé à la réservation')
        bus=get(db,c.id,'ticket_buses',str(tr.get('busId','')))
        if bus.get('active') is False or bus.get('status') in {'Maintenance','En panne','Indisponible','Hors service'}:raise HTTPException(409,'Véhicule indisponible')
        route=next((r for r in rows(db,c.id,'ticket_routes') if r['id']==tr.get('routeId')),{});
        allocated=[x for kind in ('tickets','ticket_holds','ticket_reservations') for x in rows(db,c.id,kind) if active(x) and x.get('tripId')==tr['id']]
        seats=[]
        for s in bus_seats(bus):
            fare=route_fare(route,tr,segment,s['class'])
            valid=fare is not None and fare>=100 and fare==int(fare)
            seats.append({'label':str(s['label']),'class':s['class'],'row':s.get('row'),'col':s.get('col'),'fare':int(fare) if valid else None,'available':valid and not any(str(x.get('seat'))==str(s['label']) and overlap(tr,segment,x) for x in allocated)})
        return {'id':tr['id'],**segment,'departureAt':tr['departureAt'],'bus':bus.get('name',''),'stops':journey_stops(tr),'registration':bus.get('registration',''),'seats':seats,'available':sum(s['available'] for s in seats)}

    @app.get('/api/v2/passenger/config')
    def config(db=Depends(session)):
        c=company(db);cities={s for t in rows(db,c.id,'ticket_trips') for s in safe_stops(t)}
        routes={}
        for tr in rows(db,c.id,'ticket_trips'):
            try:
                q=quote_trip(db,c,tr,canonical_segment(tr,{}));prices=[seat['fare'] for seat in q['seats'] if seat['available'] and seat['fare'] is not None]
                if not prices:continue
                key=(q['boardingPoint'],q['dropPoint']);r=routes.setdefault(key,{'origin':key[0],'destination':key[1],'fare':min(prices),'departures':0})
                r['fare']=min(r['fare'],min(prices));r['departures']+=1
            except HTTPException:continue
        agencies=[]
        for agency in rows(db,c.id,'agencies'):
            if agency.get('active') is False:continue
            out=env['agency_public_info'](db,c.id,agency.get('name',''))
            phone=str(agency.get('phone') or c.phone or '')
            agencies.append({k:out.get(k,'') for k in ('name','city','address','pickupDirections','mapsUrl')}|{'id':agency['id'],'phone':phone})
        return {'version':'1.3.0','company':c.name,'phone':c.phone,'cities':sorted(cities),'routes':list(routes.values())[:12],'agencies':agencies,'paymentEnabled':payment_enabled(db,c),'directPaymentEnabled':payment_enabled(db,c) and bool((c.settings or {}).get('yengaDirectEnabled')),'walletEnabled':wallet_enabled(c,db),'loyaltyEnabled':loyalty_policy(c).enabled,'currency':'XOF'}
    def safe_stops(tr):
        try:return journey_stops(tr)
        except HTTPException:return []

    @app.get('/api/v2/passenger/trips')
    def search(origin:str,destination:str,date:str,category:Literal['adult','child']='adult',db=Depends(session)):
        c=company(db)
        try:datetime.strptime(date,'%Y-%m-%d')
        except ValueError:raise HTTPException(422,'Date invalide') from None
        result=[]
        for tr in rows(db,c.id,'ticket_trips'):
            if not str(tr.get('departureAt','')).startswith(date):continue
            try:result.append(quote_trip(db,c,tr,{**canonical_segment(tr,{'boardingPoint':origin,'dropPoint':destination}),'passengerCategory':category}))
            except HTTPException:continue
        return {'trips':sorted(result,key=lambda t:t['departureAt'])[:100]}

    @app.post('/api/v2/passenger/register')
    def register(req:Credentials,db=Depends(session)):
        c=company(db,True);email=req.email.strip().casefold()
        if '@' not in email or '.' not in email.rsplit('@',1)[-1] or not req.name.strip():raise HTTPException(422,'Nom et adresse e-mail valides requis')
        # Public registration cannot claim or reveal staff customer records by telephone.
        if any(a['email']==email for a in rows(db,c.id,'passenger_accounts')):raise HTTPException(409,'Ce compte existe déjà. Connectez-vous.')
        salt=secrets.token_hex(16);digest=hashlib.pbkdf2_hmac('sha256',req.password.encode(),salt.encode(),210000).hex()
        a=put(db,c.id,'passenger_accounts',{'id':str(uuid.uuid4()),'email':email,'name':req.name.strip(),'phone':req.phone.strip(),'salt':salt,'passwordHash':digest,'createdAt':now().isoformat()})
        return new_session(db,c,a)

    @app.post('/api/v2/passenger/login')
    def login(req:Credentials,db=Depends(session)):
        c=company(db,True);email=req.email.strip().casefold();key=hashlib.sha256(email.encode()).hexdigest()
        try:limit=get(db,c.id,'passenger_login_limits',key)
        except HTTPException:limit={'id':key,'failures':0,'until':now().isoformat()}
        if limit['until']>now().isoformat() and limit['failures']>=8:raise HTTPException(429,'Trop de tentatives. Réessayez dans quinze minutes.')
        a=next((a for a in rows(db,c.id,'passenger_accounts') if a['email']==email),None)
        digest=hashlib.pbkdf2_hmac('sha256',req.password.encode(),(a['salt'] if a else 'invalid-account-salt').encode(),210000).hex()
        if not a or not hmac.compare_digest(digest,a['passwordHash']):
            put(db,c.id,'passenger_login_limits',{'id':key,'failures':(limit['failures'] if limit['until']>now().isoformat() else 0)+1,'until':(now()+timedelta(minutes=15)).isoformat()});db.commit();raise HTTPException(401,'Adresse ou mot de passe incorrect')
        put(db,c.id,'passenger_login_limits',{'id':key,'failures':0,'until':now().isoformat()})
        return new_session(db,c,a)

    @app.get('/api/v2/passenger/me')
    def me(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);return profile(account(db,c,authorization))

    @app.post('/api/v2/passenger/logout')
    def logout(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);account(db,c,authorization);key=hashlib.sha256(authorization.removeprefix('Bearer ').encode()).hexdigest();s=get(db,c.id,'passenger_sessions',key);put(db,c.id,'passenger_sessions',{**s,'revoked':True});db.commit();return {'ok':True}

    @app.get('/api/v2/passenger/wallet/card')
    def read_card(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization);require_wallet(c,db);return {'card':card_public(card_for(db,c,a))}
    @app.post('/api/v2/passenger/wallet/card')
    def create_card(req:CardSetup,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);require_wallet(c,db);wallet_password(db,c,a,req.password)
        existing=card_for(db,c,a)
        if existing:raise HTTPException(409,'Bloquez votre ancienne carte avant d’en créer une autre')
        salt=secrets.token_hex(16);ident=str(uuid.uuid4())
        card=put(db,c.id,'passenger_wallet_cards',{'id':ident,'accountId':a['id'],'code':'YP-'+secrets.token_hex(10).upper(),'active':True,'tagLinked':False,'pinSalt':salt,'pinHash':hashlib.pbkdf2_hmac('sha256',req.pin.encode(),salt.encode(),210000).hex(),'createdAt':now().isoformat()})
        db.commit();return {'card':card_public(card)}
    @app.post('/api/v2/passenger/wallet/card/pair')
    def pair_card(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);require_wallet(c,db);card=card_for(db,c,a)
        if not card or card.get('tagLinked'):raise HTTPException(409,'Carte virtuelle active non associée requise')
        card=put(db,c.id,'passenger_wallet_cards',{**card,'pairingCode':secrets.token_urlsafe(24),'pairingExpiresAt':(now()+timedelta(minutes=10)).isoformat()});db.commit();return {'card':card_public(card)}
    @app.post('/api/v2/passenger/wallet/card/block')
    def block_card(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);require_wallet(c,db);card=card_for(db,c,a)
        if card:put(db,c.id,'passenger_wallet_cards',{**card,'active':False,'pairingCode':'','blockedAt':now().isoformat()})
        db.commit();return {'card':None}
    @app.post('/api/v2/passenger-admin/wallet/link')
    def link_card(req:CardLink,token=Depends(env['read_token']),db=Depends(session)):
        c,u=wallet_staff(db,token);tag=req.tag.strip().upper()
        if tag.startswith('YP-'):raise HTTPException(422,'Identifiant physique invalide')
        card=next((x for x in rows(db,c.id,'passenger_wallet_cards') if x.get('active') and not x.get('tagLinked') and x.get('pairingCode')==req.pairingCode and str(x.get('pairingExpiresAt',''))>now().isoformat()),None)
        if not card:raise HTTPException(409,'Code d’association expiré ou invalide')
        if any(x.get('tag')==tag for x in rows(db,c.id,'passenger_wallet_cards')):raise HTTPException(409,'Cette carte physique a déjà été attribuée')
        put(db,c.id,'passenger_wallet_cards',{**card,'tag':tag,'tagLinked':True,'pairingCode':'','linkedBy':u.id,'linkedAt':now().isoformat()});db.commit();return {'ok':True}
    @app.post('/api/v2/passenger-admin/wallet/lookup')
    def counter_lookup(req:CardProof,token=Depends(env['read_token']),db=Depends(session)):
        c,u=wallet_staff(db,token);a=staff_card_account(db,c,req);db.commit();return {'name':a['name'],'phone':a['phone'],'balance':wallet_view(db,c,a)['balance']}
    @app.post('/api/v2/passenger-admin/wallet/topup')
    def counter_topup(req:CounterTopup,token=Depends(env['read_token']),db=Depends(session)):
        c,u=wallet_staff(db,token);a=staff_card_account(db,c,req);ident='cash-'+req.id
        old=db.get(Entity,{'company_id':c.id,'entity_type':'passenger_wallet_cash_topups','entity_id':ident})
        if old:
            if old.payload.get('accountId')!=a['id'] or old.payload.get('amount')!=req.amount or old.payload.get('paymentMethod')!=req.paymentMethod or old.payload.get('reference')!=req.reference:raise HTTPException(409,'Référence utilisée')
            db.commit();return {'balance':wallet_view(db,c,a)['balance'],'id':ident}
        if any(x.get('reference')==req.reference and x.get('paymentMethod')==req.paymentMethod for x in rows(db,c.id,'passenger_wallet_cash_topups')):raise HTTPException(409,'Référence de versement déjà utilisée')
        pending=sum(x['amount'] for x in rows(db,c.id,'passenger_wallet_topups') if x.get('accountId')==a['id'] and x.get('status')!='Créditée')
        if wallet_view(db,c,a)['balance']+pending+req.amount>200000:raise HTTPException(409,'Plafond du portefeuille test atteint')
        at=now().isoformat();put(db,c.id,'passenger_wallet_entries',{'id':ident,'accountId':a['id'],'delta':req.amount,'kind':'Recharge guichet (test)','reference':req.reference,'createdAt':at})
        put(db,c.id,'passenger_wallet_cash_topups',{'id':ident,'accountId':a['id'],'amount':req.amount,'paymentMethod':req.paymentMethod,'reference':req.reference,'status':'Créditée','createdBy':u.id,'agency':u.agency,'createdAt':at});db.commit();return {'balance':wallet_view(db,c,a)['balance'],'id':ident}
    @app.post('/api/v2/passenger-admin/wallet/book')
    def counter_book(req:CounterWalletBooking,token=Depends(env['read_token']),db=Depends(session)):
        from .permissions import allowed
        c,u=wallet_staff(db,token)
        if not allowed(u,'tickets.sell'):raise HTTPException(403,'Droits de vente requis')
        a=staff_card_account(db,c,req)
        return spend_credit(db,c,a,req,u,'YAM PASS')
    @app.get('/api/v2/passenger/loyalty')
    def loyalty(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization);return loyalty_state(db,c,a)
    @app.post('/api/v2/passenger/loyalty/redeem')
    def redeem(req:LoyaltyRedeem,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);cfg=loyalty_policy(c)
        if not cfg.enabled:raise HTTPException(403,'Programme fidélité désactivé')
        wallet_password(db,c,a,req.password);ident='redeem-'+req.id
        existing=db.get(Entity,{'company_id':c.id,'entity_type':'passenger_loyalty_entries','entity_id':ident})
        if existing:
            if existing.payload.get('accountId')!=a['id'] or existing.payload.get('pointsDelta')!=-req.points:raise HTTPException(409,'Référence utilisée')
            db.commit();return loyalty_state(db,c,a)
        if loyalty_state(db,c,a)['points']<req.points:raise HTTPException(409,'Points insuffisants')
        put(db,c.id,'passenger_loyalty_entries',{'id':ident,'accountId':a['id'],'pointsDelta':-req.points,'creditDelta':req.points*cfg.valuePerPoint,'kind':'Conversion en crédit transport','createdAt':now().isoformat()});db.commit();return loyalty_state(db,c,a)
    @app.post('/api/v2/passenger/loyalty/book')
    def loyalty_book(req:WalletBooking,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization)
        if not loyalty_policy(c).enabled:raise HTTPException(403,'Programme fidélité désactivé')
        wallet_password(db,c,a,req.password);actor=SimpleNamespace(id='passenger:'+a['id'],name=a['name'],agency='Vente en ligne',role='online_sales',modules={})
        return spend_credit(db,c,a,req,actor,'Fidélité')
    @app.get('/api/v2/passenger-admin/loyalty-settings')
    def get_loyalty_settings(token=Depends(env['read_token']),db=Depends(session)):
        from .permissions import allowed
        c,u=env['resolve_company_user'](token,db)
        if not allowed(u,'settings.manage'):raise HTTPException(403,'Droits administrateur requis')
        return loyalty_policy(c).model_dump()
    @app.put('/api/v2/passenger-admin/loyalty-settings')
    def set_loyalty_settings(req:LoyaltySettings,token=Depends(env['read_token']),db=Depends(session)):
        from .permissions import allowed
        lock_company(db,Company,token.get('cid'));c,u=env['resolve_company_user'](token,db)
        if not allowed(u,'settings.manage'):raise HTTPException(403,'Droits administrateur requis')
        if req.pointsPer1000*req.valuePerPoint>1000:raise HTTPException(422,'La récompense ne peut dépasser le montant payé')
        c.settings={**(c.settings or {}),'passengerLoyalty':req.model_dump()};db.commit();return req.model_dump()
    @app.get('/api/v2/passenger/wallet')
    def wallet(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization);require_wallet(c,db);return wallet_view(db,c,a)

    @app.post('/api/v2/passenger/wallet/topups')
    def topup(req:WalletTopup,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);require_wallet(c,db)
        ident='wallet-'+req.id
        try:o=get(db,c.id,'passenger_wallet_topups',ident)
        except HTTPException:o=None
        if o:
            if o['accountId']!=a['id'] or o['amount']!=req.amount:raise HTTPException(409,'Référence de recharge déjà utilisée')
            return wallet_view(db,c,a)
        # Bound test exposure. Include open or ambiguous topups; never silently create another intent.
        view=wallet_view(db,c,a)
        outstanding=sum(x['amount'] for x in rows(db,c.id,'passenger_wallet_topups') if x.get('accountId')==a['id'] and x.get('status')!='Créditée')
        if view['balance']+outstanding+req.amount>200000:raise HTTPException(409,'Plafond du portefeuille de test atteint')
        o=put(db,c.id,'passenger_wallet_topups',{'id':ident,'accountId':a['id'],'amount':req.amount,'status':'Préparation','merchantRef':(c.settings or {}).get('yengaMerchantRef') or 'legacy','createdAt':now().isoformat()});db.commit()
        try:
            intent=provider(db,c,'create',ident,req.amount,'Recharge YAM PASS (test)',version=o['merchantRef']);iid=yengapay.intent_id(intent);url=yengapay.checkout_url(intent)
            if not iid:raise HTTPException(502,'Identifiant de paiement manquant')
        except HTTPException:
            lock_company(db,Company,c.id);db.expire_all();o=get(db,c.id,'passenger_wallet_topups',ident)
            put(db,c.id,'passenger_wallet_topups',{**o,'status':'À vérifier'});db.commit();raise
        lock_company(db,Company,c.id);db.expire_all();o=get(db,c.id,'passenger_wallet_topups',ident)
        put(db,c.id,'passenger_wallet_topups',{**o,'status':'En attente','intentId':iid,'checkoutUrl':url});db.commit();return wallet_view(db,c,a)

    @app.post('/api/v2/passenger/wallet/topups/{ident}/verify')
    def verify_topup(ident:str,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization);require_wallet(c,db);o=get(db,c.id,'passenger_wallet_topups',ident)
        if o['accountId']!=a['id']:raise HTTPException(404,'Recharge introuvable')
        if o['status']=='Créditée':return wallet_view(db,c,a)
        if not o.get('intentId'):raise HTTPException(409,'Recharge à vérifier avec la compagnie')
        if not yengapay.verified_paid(provider(db,c,'retrieve',o['intentId'],version=o.get('merchantRef','legacy')),o):return wallet_view(db,c,a)
        lock_company(db,Company,c.id);db.expire_all();o=get(db,c.id,'passenger_wallet_topups',ident)
        if o['status']!='Créditée':
            put(db,c.id,'passenger_wallet_entries',{'id':'credit-'+ident,'accountId':a['id'],'delta':o['amount'],'kind':'Recharge','reference':ident,'createdAt':now().isoformat()})
            put(db,c.id,'passenger_wallet_topups',{**o,'status':'Créditée','checkoutUrl':'','creditedAt':now().isoformat()})
        db.commit();return wallet_view(db,c,a)

    def spend_credit(db,c,a,req,actor,method):
        try:existing=get(db,c.id,'passenger_orders',req.id)
        except HTTPException:existing=None
        if existing:
            if existing['accountId']!=a['id'] or existing.get('walletPayment')!=(method=='YAM PASS') or existing.get('loyaltyPayment')!=(method=='Fidélité') or existing['tripId']!=req.tripId or existing['seat']!=req.seat:raise HTTPException(409,'Référence déjà utilisée')
            db.commit();return public_order(db,c,existing)
        tr=get(db,c.id,'ticket_trips',req.tripId);payload=req.model_dump(exclude={'password','pin','cardCode'})
        segment=canonical_segment(tr,payload);segment['passengerCategory']=req.passengerCategory
        quote=quote_trip(db,c,tr,segment);seat=next((x for x in quote['seats'] if x['label']==req.seat and x['available']),None)
        if not seat:raise HTTPException(409,'Place indisponible')
        amount=seat['fare'];wallet=method=='YAM PASS'
        balance=wallet_view(db,c,a)['balance'] if wallet else loyalty_state(db,c,a)['credit']
        if balance<amount:raise HTTPException(409,'Solde transport insuffisant')
        pnr='YT-'+secrets.token_hex(12).upper()
        ticket={'id':'online-'+req.id,'pnr':pnr,'tripId':req.tripId,'seat':req.seat,**segment,'passengerName':req.passengerName,'phone':req.phone,'fare':amount,'paid':amount,'paymentMethod':method,'paymentReference':req.id}
        result=env['passenger_issue_ticket'](ConfirmRequest(ticket=ticket),c,actor,db,wallet_authorized=True)
        at=now().isoformat()
        if wallet:put(db,c.id,'passenger_wallet_entries',{'id':'debit-'+req.id,'accountId':a['id'],'delta':-amount,'kind':'Billet','reference':pnr,'createdAt':at})
        else:put(db,c.id,'passenger_loyalty_entries',{'id':'spend-'+req.id,'accountId':a['id'],'pointsDelta':0,'creditDelta':-amount,'kind':'Billet','reference':pnr,'createdAt':at})
        order=put(db,c.id,'passenger_orders',{'id':req.id,**payload,**segment,'accountId':a['id'],'pnr':pnr,'amount':amount,'status':'Billet confirmé','walletPayment':wallet,'loyaltyPayment':not wallet,'ticketId':result['ticket']['id'],'departureAt':tr['departureAt'],'createdAt':at,'paidAt':at})
        if wallet:loyalty_earn(db,c,a,order)
        db.commit();return public_order(db,c,order)
    @app.post('/api/v2/passenger/wallet/book')
    def wallet_book(req:WalletBooking,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);require_wallet(c,db);wallet_password(db,c,a,req.password)
        actor=SimpleNamespace(id='passenger:'+a['id'],name=a['name'],agency='Vente en ligne',role='online_sales',modules={})
        return spend_credit(db,c,a,req,actor,'YAM PASS')

    @app.get('/api/v2/passenger/orders')
    def orders(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization)
        return {'orders':[public_order(db,c,o) for o in sorted(rows(db,c.id,'passenger_orders'),key=lambda o:o['createdAt'],reverse=True) if o['accountId']==a['id']]}

    @app.post('/api/v2/passenger/orders')
    def book(req:Booking,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization)
        try:existing=get(db,c.id,'passenger_orders',req.id)
        except HTTPException:existing=None
        if existing:
            if existing['accountId']!=a['id']:raise HTTPException(404,'Commande introuvable')
            return public_order(db,c,existing)
        if not payment_enabled(db,c):raise HTTPException(503,'Le paiement en ligne sera disponible après activation par la compagnie.')
        if req.paymentMode=='direct' and not (c.settings or {}).get('yengaDirectEnabled'):raise HTTPException(503,'Le paiement intégré attend son activation par la compagnie.')
        tr=get(db,c.id,'ticket_trips',req.tripId);segment=canonical_segment(tr,req.model_dump());segment['passengerCategory']=req.passengerCategory
        quote=quote_trip(db,c,tr,segment);seat=next((s for s in quote['seats'] if s['label']==req.seat),None)
        if not seat or not seat['available']:raise HTTPException(409,'Ce siège vient d’être pris. Choisissez une autre place.')
        expires=min(now()+timedelta(minutes=15),departure(tr));hold_id='passenger-'+req.id
        put(db,c.id,'ticket_holds',{'id':hold_id,'tripId':req.tripId,'seat':req.seat,**segment,'status':'Bloquée','expiresAt':expires.isoformat(),'createdBy':'passenger:'+a['id'],'deviceId':req.id})
        o=put(db,c.id,'passenger_orders',{'id':req.id,**req.model_dump(exclude={'id'}),**segment,'accountId':a['id'],'pnr':'YT-'+secrets.token_hex(12).upper(),'amount':seat['fare'],'status':'Préparation du paiement','merchantRef':(c.settings or {}).get('yengaMerchantRef') or 'legacy','expiresAt':expires.isoformat(),'departureAt':tr['departureAt'],'holdId':hold_id,'createdAt':now().isoformat()});db.commit()
        try:
            direct=None
            if req.paymentMode=='direct':
                direct=provider(db,c,'direct_init',req.id,o['amount'],segment['boardingPoint']+' → '+segment['dropPoint'],version=o['merchantRef']);iid=direct['intentId'];url=''
            else:
                intent=provider(db,c,'create',req.id,o['amount'],segment['boardingPoint']+' → '+segment['dropPoint'],version=o['merchantRef']);iid=yengapay.intent_id(intent);url=yengapay.checkout_url(intent)
            if not iid:raise HTTPException(502,'Identifiant du paiement manquant')
        except HTTPException:
            lock_company(db,Company,c.id);o=get(db,c.id,'passenger_orders',req.id);put(db,c.id,'passenger_orders',{**o,'status':'À vérifier','message':'La création du paiement n’a pas pu être confirmée. Contactez la compagnie avec cette référence avant tout nouveau paiement.'});db.commit();raise
        lock_company(db,Company,c.id);o=get(db,c.id,'passenger_orders',req.id);o=put(db,c.id,'passenger_orders',{**o,'intentId':iid,'checkoutUrl':url,'status':'En attente du paiement',**({'direct':direct} if direct else {})});db.commit();return public_order(db,c,o)

    @app.post('/api/v2/passenger/orders/{order_id}/direct')
    def direct_payment(order_id:str,req:DirectPaymentAction,authorization:str=Header(default=''),db=Depends(session)):
        import re
        c=company(db,True);a=account(db,c,authorization);db.expire_all();o=get(db,c.id,'passenger_orders',order_id)
        if o['accountId']!=a['id']:raise HTTPException(404,'Commande introuvable')
        d=o.get('direct') or {}
        if o.get('ticketId') or not d or o.get('status')!='En attente du paiement' or not payment_enabled(db,c):raise HTTPException(409,'Commande non disponible')
        expiry=min(datetime.fromisoformat(d['expiresAt']),datetime.fromisoformat(o['expiresAt']))
        if expiry<=now():raise HTTPException(409,'Paiement expiré : vérifiez la commande')
        raw=re.sub(r'[\s-]','',req.phone)
        if not re.fullmatch(r'(?:\+226|226)?[0-9]{8}',raw):raise HTTPException(422,'Numéro burkinabè invalide')
        phone='+226'+raw[-8:];digest=hashlib.sha256(phone.encode()).hexdigest()
        op=next((x for x in d['operators'] if x['code']==req.operatorCode),None)
        if not op or op['totalAmount']!=req.expectedTotal:raise HTTPException(422,'Opérateur ou montant incorrect')
        phase=d['phase'];flow=op['flow']
        if req.action=='otp':
            if flow!='TWO_STEP' or phase!='READY' or req.otp:raise HTTPException(409,'Demande déjà en cours')
            next_phase='OTP_SENDING'
        else:
            valid=(flow=='PUSH' and phase=='READY' and not req.otp) or (flow=='ONE_STEP' and phase=='READY' and re.fullmatch(r'[0-9]{4,10}',req.otp)) or (flow=='TWO_STEP' and phase=='OTP_READY' and d.get('operatorCode')==req.operatorCode and d.get('phoneHash')==digest and re.fullmatch(r'[0-9]{4,10}',req.otp))
            if not valid:raise HTTPException(409,'Code ou étape de validation incorrecte')
            next_phase='PAY_SUBMITTED'
        # Commit before the provider call: a timeout never permits a duplicate debit.
        d={**d,'phase':next_phase,'operatorCode':req.operatorCode,'phoneHash':digest}
        o=put(db,c.id,'passenger_orders',{**o,'direct':d});db.commit()
        try:
            provider(db,c,'direct_send','send-otp' if req.action=='otp' else 'pay',o['intentId'],req.operatorCode,phone,req.otp,version=o.get('merchantRef','legacy'))
        except HTTPException:
            return public_order(db,c,o)
        if req.action=='otp':
            lock_company(db,Company,c.id);db.expire_all();o=get(db,c.id,'passenger_orders',order_id)
            if o['direct']['phase']=='OTP_SENDING':
                o=put(db,c.id,'passenger_orders',{**o,'direct':{**o['direct'],'phase':'OTP_READY'}});db.commit()
        return public_order(db,c,o)

    def verify_order(db,c,a,o):
        if o.get('ticketId') or o.get('status')=='Paiement reçu · assistance requise':return public_order(db,c,o)
        if not o.get('intentId'):raise HTTPException(409,'Paiement à vérifier par la compagnie avec la référence de commande')
        if o.get('direct') and o['direct'].get('phase')!='PAY_SUBMITTED':return public_order(db,c,o)
        data=provider(db,c,'retrieve',o['intentId'],version=o.get('merchantRef','legacy'))
        if not (yengapay.direct_verified_paid(data,o) if o.get('direct') else yengapay.verified_paid(data,o)):return public_order(db,c,o)
        lock_company(db,Company,c.id);db.expire_all();o=get(db,c.id,'passenger_orders',o['id'])
        if o.get('ticketId'):return public_order(db,c,o)
        actor=SimpleNamespace(id='passenger:'+a['id'],name=a['name'],agency='Vente en ligne',role='online_sales',modules={})
        t={'id':'online-'+o['id'],'pnr':o['pnr'],'tripId':o['tripId'],'seat':o['seat'],'boardingPoint':o['boardingPoint'],'dropPoint':o['dropPoint'],'passengerCategory':o['passengerCategory'],'passengerName':o['passengerName'],'phone':o['phone'],'fare':o['amount'],'paid':o['amount'],'paymentMethod':'YengaPay','paymentReference':o['intentId']}
        try:
            # An expired hold must not take precedence over a subsequent counter sale.
            # Seat/fare/status are checked again by the same atomic staff booking rule.
            with db.begin_nested():
                h=get(db,c.id,'ticket_holds',o['holdId'])
                if not active(h):put(db,c.id,'ticket_holds',{**h,'status':'Libérée'})
                result=env['passenger_issue_ticket'](ConfirmRequest(ticket=t,holdId=o['holdId'] if active(h) else ''),c,actor,db)
                o=put(db,c.id,'passenger_orders',{**o,'status':'Billet confirmé','ticketId':result['ticket']['id'],'paidAt':now().isoformat()});loyalty_earn(db,c,a,o)
        except HTTPException:
            o=put(db,c.id,'passenger_orders',{**o,'status':'Paiement reçu · assistance requise','message':'Paiement reçu. Votre place nécessite une vérification par la compagnie. Ne payez pas une seconde fois.'})
        db.commit();return public_order(db,c,o)

    @app.post('/api/v2/passenger/orders/{order_id}/verify')
    def verify(order_id:str,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization);o=get(db,c.id,'passenger_orders',order_id)
        if o['accountId']!=a['id']:raise HTTPException(404,'Commande introuvable')
        return verify_order(db,c,a,o)

    def staff_access(db,token,payment=False):
        from .permissions import allowed
        c,u=env['resolve_company_user'](token,db)
        if not allowed(u,'reports.view') or (payment and not allowed(u,'tickets.payment')):raise HTTPException(403,'Action non autorisée')
        return c,u

    @app.get('/api/v2/passenger-admin/orders')
    def staff_orders(token=Depends(env['read_token']),db=Depends(session)):
        c,u=staff_access(db,token)
        fields=('id','amount','status','passengerName','phone','boardingPoint','dropPoint','departureAt','seat','intentId','ticketId','message','createdAt')
        return {'orders':[{k:o.get(k) for k in fields} for o in sorted(rows(db,c.id,'passenger_orders'),key=lambda o:o['createdAt'],reverse=True)[:200]]}

    @app.post('/api/v2/passenger-admin/orders/{order_id}/verify')
    def staff_verify(order_id:str,token=Depends(env['read_token']),db=Depends(session)):
        c,u=staff_access(db,token,True);o=get(db,c.id,'passenger_orders',order_id);a=get(db,c.id,'passenger_accounts',o['accountId'])
        return verify_order(db,c,a,o)

    def valid_birthdate(value):
        if not value:return ''
        try:d=datetime.strptime(value,'%Y-%m-%d').date()
        except ValueError:raise HTTPException(422,'Date de naissance invalide') from None
        if d>now().date() or d.year<1900:raise HTTPException(422,'Date de naissance invalide')
        return value

    @app.put('/api/v2/passenger/me')
    def edit_profile(req:ProfileEdit,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization)
        a=put(db,c.id,'passenger_accounts',{**a,'name':req.name.strip(),'phone':req.phone.strip()});db.commit();return profile(a)

    @app.post('/api/v2/passenger/password')
    def edit_password(req:PasswordEdit,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization)
        digest=hashlib.pbkdf2_hmac('sha256',req.currentPassword.encode(),a['salt'].encode(),210000).hex()
        if not hmac.compare_digest(digest,a['passwordHash']):raise HTTPException(403,'Mot de passe actuel incorrect')
        salt=secrets.token_hex(16);put(db,c.id,'passenger_accounts',{**a,'salt':salt,'passwordHash':hashlib.pbkdf2_hmac('sha256',req.newPassword.encode(),salt.encode(),210000).hex()})
        current=hashlib.sha256(authorization.removeprefix('Bearer ').encode()).hexdigest()
        for sess in rows(db,c.id,'passenger_sessions'):
            if sess['accountId']==a['id'] and sess['id']!=current:put(db,c.id,'passenger_sessions',{**sess,'revoked':True})
        db.commit();return {'ok':True}

    @app.get('/api/v2/passenger/travellers')
    def travellers(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization)
        return {'travellers':a.get('travellers',[])}

    @app.put('/api/v2/passenger/travellers/{traveller_id}')
    def save_traveller(traveller_id:str,req:Traveller,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization)
        if req.id!=traveller_id:raise HTTPException(422,'Référence du voyageur invalide')
        item=req.model_dump();item['birthDate']=valid_birthdate(item['birthDate']);items=[x for x in a.get('travellers',[]) if x['id']!=req.id]
        if len(items)>=12:raise HTTPException(422,'Douze voyageurs maximum par compte')
        items.append(item);put(db,c.id,'passenger_accounts',{**a,'travellers':items});db.commit();return {'travellers':items}

    @app.delete('/api/v2/passenger/travellers/{traveller_id}')
    def delete_traveller(traveller_id:str,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);items=[x for x in a.get('travellers',[]) if x['id']!=traveller_id]
        put(db,c.id,'passenger_accounts',{**a,'travellers':items});db.commit();return {'travellers':items}

    @app.get('/api/v2/passenger/favourites')
    def favourites(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization);return {'favourites':a.get('favourites',[])}

    @app.post('/api/v2/passenger/favourites')
    def favourite(req:Favourite,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);segment=None
        for tr in rows(db,c.id,'ticket_trips'):
            try:segment=canonical_segment(tr,{'boardingPoint':req.origin,'dropPoint':req.destination});break
            except HTTPException:continue
        if not segment:raise HTTPException(422,'Cette ligne ne fait pas partie du réseau')
        item={'origin':segment['boardingPoint'],'destination':segment['dropPoint']};items=a.get('favourites',[])
        items=[x for x in items if x!=item] if item in items else [*items,item]
        if len(items)>20:raise HTTPException(422,'Vingt trajets favoris maximum')
        put(db,c.id,'passenger_accounts',{**a,'favourites':items});db.commit();return {'favourites':items}

    @app.get('/api/v2/passenger/requests')
    def requests(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization)
        return {'requests':[r for r in rows(db,c.id,'passenger_requests') if r['accountId']==a['id']]}

    @app.post('/api/v2/passenger/requests')
    def service_request(req:ServiceRequest,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization)
        if req.orderId:
            o=get(db,c.id,'passenger_orders',req.orderId)
            if o['accountId']!=a['id']:raise HTTPException(404,'Commande introuvable')
        existing=next((r for r in rows(db,c.id,'passenger_requests') if r['id']==req.id),None)
        if existing:
            if existing['accountId']!=a['id']:raise HTTPException(404,'Demande introuvable')
            return existing
        if sum(r['accountId']==a['id'] and r['status']!='Clôturée' for r in rows(db,c.id,'passenger_requests'))>=10:raise HTTPException(429,'Vous avez déjà dix demandes en cours')
        item=put(db,c.id,'passenger_requests',{**req.model_dump(),'accountId':a['id'],'passengerName':a['name'],'phone':a.get('phone',''),'status':'Reçue','createdAt':now().isoformat(),'reply':''});db.commit();return item

    @app.get('/api/v2/passenger-admin/requests')
    def staff_requests(token=Depends(env['read_token']),db=Depends(session)):
        c,u=staff_access(db,token);return {'requests':sorted(rows(db,c.id,'passenger_requests'),key=lambda r:r['createdAt'],reverse=True)[:200]}

    @app.put('/api/v2/passenger-admin/requests/{request_id}')
    def staff_reply(request_id:str,req:RequestReply,token=Depends(env['read_token']),db=Depends(session)):
        c,u=staff_access(db,token,True);lock_company(db,Company,c.id);r=get(db,c.id,'passenger_requests',request_id)
        r=put(db,c.id,'passenger_requests',{**r,**req.model_dump(),'repliedAt':now().isoformat()});db.commit();return r

    @app.get('/api/v2/passenger/shipments/{code}')
    def shipment_status(code:str,db=Depends(session)):
        c=company(db)
        if len(code)>120:raise HTTPException(422,'Référence invalide')
        idx=db.get(env['ShipmentIndexV3'],{'company_id':c.id,'code':code.strip().upper()})
        if not idx:raise HTTPException(404,'Envoi introuvable. Vérifiez la référence sur votre reçu.')
        source=idx.public_payload or {}
        return {k:source.get(k,'') for k in ('code','status','origin','destination','createdAt','updatedAt')}
)
    paymentMode:Literal['checkout','direct']='checkout'


class DirectPaymentAction(BaseModel):
    action:Literal['otp','pay']
    operatorCode:str=Field(max_length=20)
    phone:str=Field(max_length=20)
    expectedTotal:int=Field(strict=True,ge=1)
    otp:str=Field(default='',max_length=10)

class WalletTopup(BaseModel):
    id:str=Field(pattern=r'^[a-zA-Z0-9-]{16,80}$')
    amount:int=Field(ge=100,le=50000,strict=True)

class WalletBooking(Booking):
    password:str=Field(min_length=10,max_length=200)

class CardSetup(BaseModel):
    password:str=Field(min_length=10,max_length=200)
    pin:str=Field(pattern=r'^\d{6}$')

class CardLink(BaseModel):
    pairingCode:str=Field(min_length=16,max_length=100)
    tag:str=Field(min_length=4,max_length=100,pattern=r'^[A-Za-z0-9:_-]+$')

class CardProof(BaseModel):
    cardCode:str=Field(min_length=4,max_length=100)
    pin:str=Field(pattern=r'^\d{6}$')

class CounterTopup(CardProof):
    id:str=Field(pattern=r'^[a-zA-Z0-9-]{16,80}$')
    amount:int=Field(ge=100,le=50000,strict=True)
    paymentMethod:Literal['Espèces','Mobile Money']
    reference:str=Field(min_length=3,max_length=100)

class CounterWalletBooking(Booking,CardProof):
    pass

class LoyaltySettings(BaseModel):
    enabled:bool=False
    pointsPer1000:int=Field(default=1,ge=0,le=1000)
    valuePerPoint:int=Field(default=10,ge=1,le=1000)

class LoyaltyRedeem(BaseModel):
    id:str=Field(pattern=r'^[a-zA-Z0-9-]{16,80}$')
    points:int=Field(gt=0,le=1000000,strict=True)
    password:str=Field(min_length=10,max_length=200)

class Traveller(BaseModel):
    id:str=Field(pattern=r'^[a-zA-Z0-9-]{8,80}$')
    name:str=Field(min_length=2,max_length=120)
    phone:str=Field(default='',max_length=30)
    birthDate:str=Field(default='',max_length=10)

class ProfileEdit(BaseModel):
    name:str=Field(min_length=2,max_length=120)
    phone:str=Field(min_length=8,max_length=30)

class PasswordEdit(BaseModel):
    currentPassword:str=Field(min_length=10,max_length=200)
    newPassword:str=Field(min_length=10,max_length=200)

class Favourite(BaseModel):
    origin:str=Field(min_length=1,max_length=160)
    destination:str=Field(min_length=1,max_length=160)

class ServiceRequest(BaseModel):
    id:str=Field(pattern=r'^[a-zA-Z0-9-]{16,80}$')
    orderId:str=Field(default='',max_length=80)
    kind:Literal['Modification','Annulation / remboursement','Bagages','Assistance','Autre']
    message:str=Field(min_length=8,max_length=1500)

class RequestReply(BaseModel):
    status:Literal['Reçue','En traitement','Clôturée']
    reply:str=Field(min_length=3,max_length=1500)

def install(app,env):
    Entity,Company=env['EntityV3'],env['Company']; session=env['db_session']; now=env['utcnow']
    def rows(db,cid,kind):
        return [dict(x.payload) for x in db.scalars(select(Entity).where(Entity.company_id==cid,Entity.entity_type==kind,Entity.deleted.is_(False))).all()]
    def get(db,cid,kind,key):
        r=db.get(Entity,{'company_id':cid,'entity_type':kind,'entity_id':key})
        if not r or r.deleted:raise HTTPException(404,'Élément introuvable')
        return dict(r.payload)
    def put(db,cid,kind,item):
        item=dict(item);key=item['id'];r=db.get(Entity,{'company_id':cid,'entity_type':kind,'entity_id':key}); version=(r.version+1) if r else 1
        item.update(companyId=cid,_serverVersion=version,_serverUpdatedAt=now().isoformat())
        if r:r.payload=item;r.version=version;r.updated_at=now()
        else:db.add(Entity(company_id=cid,entity_type=kind,entity_id=key,payload=item,version=version,updated_at=now(),deleted=False))
        db.flush();return item
    def company(db,write=False):
        c=db.scalar(select(Company).where(Company.code==os.getenv('PASSENGER_COMPANY_CODE',env['DEFAULT_COMPANY_CODE']).upper()))
        if not c or not c.active:raise HTTPException(503,'Le service de la compagnie est indisponible pour le moment')
        if write:lock_company(db,Company,c.id)
        return c
    def provider(db,c,method,*args,version=None):
        with yengapay.merchant_scope(merchant(db,Entity,c,version)):
            return getattr(yengapay,method)(*args)
    def payment_enabled(db,c):
        return (not (c.settings or {}).get('yengaMerchantRef') or bool((c.settings or {}).get('yengaEnabled'))) and provider(db,c,'configured')
    def wallet_enabled(c,db):
        # Pilot only: never enable a real-money wallet by changing a UI switch.
        return (os.getenv('YAMPASS_ENABLE')=='1' and
                provider(db,c,'mode')=='sandbox' and
                bool((c.settings or {}).get('features',{}).get('yamPass')) and payment_enabled(db,c))
    def require_wallet(c,db):
        if not wallet_enabled(c,db):raise HTTPException(503,'YAM PASS est en phase de test et n’est pas activé pour cette compagnie.')
    def wallet_view(db,c,a):
        entries=[x for x in rows(db,c.id,'passenger_wallet_entries') if x.get('accountId')==a['id']]
        topups=[x for x in rows(db,c.id,'passenger_wallet_topups') if x.get('accountId')==a['id']]
        return {'balance':sum(x['delta'] for x in entries),'currency':'XOF',
                'entries':[{k:x.get(k) for k in ('id','delta','kind','createdAt','reference')} for x in sorted(entries,key=lambda x:x['createdAt'],reverse=True)[:100]],
                'topups':[{k:x.get(k) for k in ('id','amount','status','checkoutUrl','createdAt')} for x in sorted(topups,key=lambda x:x['createdAt'],reverse=True)[:50]]}
    def wallet_password(db,c,a,password):
        key='wallet-'+a['id']
        try:limit=get(db,c.id,'passenger_login_limits',key)
        except HTTPException:limit={'id':key,'failures':0,'until':now().isoformat()}
        if limit['until']>now().isoformat() and limit['failures']>=5:raise HTTPException(429,'Trop de tentatives. Réessayez dans quinze minutes.')
        digest=hashlib.pbkdf2_hmac('sha256',password.encode(),a['salt'].encode(),210000).hex()
        if not hmac.compare_digest(digest,a['passwordHash']):
            put(db,c.id,'passenger_login_limits',{'id':key,'failures':(limit['failures'] if limit['until']>now().isoformat() else 0)+1,'until':(now()+timedelta(minutes=15)).isoformat()})
            db.commit();raise HTTPException(403,'Mot de passe incorrect')
        put(db,c.id,'passenger_login_limits',{'id':key,'failures':0,'until':now().isoformat()})
    def loyalty_policy(c):return LoyaltySettings.model_validate((c.settings or {}).get('passengerLoyalty') or {})
    def loyalty_state(db,c,a):
        entries=[x for x in rows(db,c.id,'passenger_loyalty_entries') if x.get('accountId')==a['id']]
        return {'points':sum(x.get('pointsDelta',0) for x in entries),'credit':sum(x.get('creditDelta',0) for x in entries),'policy':loyalty_policy(c).model_dump(),'entries':sorted(entries,key=lambda x:x['createdAt'],reverse=True)[:100]}
    def loyalty_earn(db,c,a,order):
        cfg=loyalty_policy(c)
        if not cfg.enabled or not order.get('ticketId') or order.get('loyaltyPayment'):return
        points=int(order['amount']*cfg.pointsPer1000//1000);ident='earn-'+order['id']
        if not points or db.get(Entity,{'company_id':c.id,'entity_type':'passenger_loyalty_entries','entity_id':ident}):return
        put(db,c.id,'passenger_loyalty_entries',{'id':ident,'accountId':a['id'],'pointsDelta':points,'creditDelta':0,'kind':'Voyage payé','reference':order['pnr'],'createdAt':now().isoformat()})
    def card_for(db,c,a):
        return next((x for x in rows(db,c.id,'passenger_wallet_cards') if x.get('accountId')==a['id'] and x.get('active')),None)
    def card_public(card):
        return {k:card.get(k) for k in ('code','active','tagLinked','createdAt','pairingCode','pairingExpiresAt')} if card else None
    def staff_card_account(db,c,req):
        code=req.cardCode.strip().upper()
        card=next((x for x in rows(db,c.id,'passenger_wallet_cards') if x.get('active') and code in {x.get('code'),x.get('tag')}),None)
        if not card:raise HTTPException(404,'Carte introuvable ou bloquée')
        ident='pin-'+card['id']
        try:limit=get(db,c.id,'passenger_login_limits',ident)
        except HTTPException:limit={'id':ident,'failures':0,'until':now().isoformat()}
        if limit['until']>now().isoformat() and limit['failures']>=5:raise HTTPException(429,'Carte temporairement bloquée après cinq tentatives')
        digest=hashlib.pbkdf2_hmac('sha256',req.pin.encode(),card['pinSalt'].encode(),210000).hex()
        if not hmac.compare_digest(digest,card['pinHash']):
            put(db,c.id,'passenger_login_limits',{'id':ident,'failures':(limit['failures'] if limit['until']>now().isoformat() else 0)+1,'until':(now()+timedelta(minutes=15)).isoformat()});db.commit();raise HTTPException(403,'Code PIN incorrect')
        put(db,c.id,'passenger_login_limits',{'id':ident,'failures':0,'until':now().isoformat()})
        return get(db,c.id,'passenger_accounts',card['accountId'])
    def wallet_staff(db,token):
        from .permissions import allowed
        lock_company(db,Company,token.get('cid'));c,u=env['resolve_company_user'](token,db);require_wallet(c,db)
        if not allowed(u,'tickets.payment'):raise HTTPException(403,'Droits de paiement Tickets requis')
        return c,u
    def profile(a):return {k:a.get(k,'') for k in ('id','name','email','phone')}
    def account(db,c,authorization):
        raw=authorization.removeprefix('Bearer ')
        if not raw or raw==authorization:raise HTTPException(401,'Connectez-vous pour retrouver vos billets')
        try:s=get(db,c.id,'passenger_sessions',hashlib.sha256(raw.encode()).hexdigest())
        except HTTPException:raise HTTPException(401,'Session expirée') from None
        if s.get('revoked') or s['expiresAt']<now().isoformat():raise HTTPException(401,'Session expirée')
        return get(db,c.id,'passenger_accounts',s['accountId'])
    def new_session(db,c,a):
        token=secrets.token_urlsafe(40)
        put(db,c.id,'passenger_sessions',{'id':hashlib.sha256(token.encode()).hexdigest(),'accountId':a['id'],'expiresAt':(now()+timedelta(days=30)).isoformat()})
        db.commit();return {'token':token,'profile':profile(a)}
    def public_order(db,c,o):
        safe={k:o.get(k) for k in ('id','amount','status','tripId','seat','boardingPoint','dropPoint','departureAt','passengerName','phone','expiresAt','checkoutUrl','message','passengerCategory','createdAt')}
        if o.get('direct'):
            safe['direct']={k:o['direct'].get(k) for k in ('operators','phase','expiresAt','operatorCode')}
        if o.get('ticketId'):
            t=get(db,c.id,'tickets',o['ticketId']);safe['ticket']={k:t.get(k) for k in ('id','pnr','passengerName','phone','seat','seatClass','boardingPoint','dropPoint','departureAt','fare','paid','status','boarded','busLabel')}
        if safe.get('ticket'):
            for k in ('seat','boardingPoint','dropPoint','departureAt'):safe[k]=safe['ticket'].get(k) or safe.get(k)
            safe['tripId']=t.get('tripId') or safe['tripId']
        tr=next((t for t in rows(db,c.id,'ticket_trips') if t['id']==safe['tripId']),{})
        safe['tripStatus']=tr.get('status','')
        safe['stops']=safe_stops(tr)
        share=next((share for share in rows(db,c.id,'trip_shares') if share.get('active') and share.get('tripId')==safe['tripId']),None)
        if share and o.get('ticketId') and safe['ticket'].get('status') not in {'Annulé','Remboursé'}:
            safe['trackingUrl']=env['PUBLIC_BASE_URL']+'/voyage/'+share['token']
        return safe
    def departure(tr):
        try:d=datetime.fromisoformat(str(tr['departureAt']).replace('Z','+00:00'));return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d
        except (ValueError,KeyError):raise HTTPException(422,'Date du départ à vérifier') from None
    def quote_trip(db,c,tr,segment):
        if not (c.settings or {}).get('modules',{}).get('tickets'):raise HTTPException(503,'La compagnie n’a pas encore ouvert la réservation de billets')
        if tr.get('status') not in {'Publié','Planifié','Opérations','Ouvert à la vente','Embarquement'} or departure(tr)<=now():raise HTTPException(409,'Ce départ est fermé à la réservation')
        bus=get(db,c.id,'ticket_buses',str(tr.get('busId','')))
        if bus.get('active') is False or bus.get('status') in {'Maintenance','En panne','Indisponible','Hors service'}:raise HTTPException(409,'Véhicule indisponible')
        route=next((r for r in rows(db,c.id,'ticket_routes') if r['id']==tr.get('routeId')),{});
        allocated=[x for kind in ('tickets','ticket_holds','ticket_reservations') for x in rows(db,c.id,kind) if active(x) and x.get('tripId')==tr['id']]
        seats=[]
        for s in bus_seats(bus):
            fare=route_fare(route,tr,segment,s['class'])
            valid=fare is not None and fare>=100 and fare==int(fare)
            seats.append({'label':str(s['label']),'class':s['class'],'row':s.get('row'),'col':s.get('col'),'fare':int(fare) if valid else None,'available':valid and not any(str(x.get('seat'))==str(s['label']) and overlap(tr,segment,x) for x in allocated)})
        return {'id':tr['id'],**segment,'departureAt':tr['departureAt'],'bus':bus.get('name',''),'stops':journey_stops(tr),'registration':bus.get('registration',''),'seats':seats,'available':sum(s['available'] for s in seats)}

    @app.get('/api/v2/passenger/config')
    def config(db=Depends(session)):
        c=company(db);cities={s for t in rows(db,c.id,'ticket_trips') for s in safe_stops(t)}
        routes={}
        for tr in rows(db,c.id,'ticket_trips'):
            try:
                q=quote_trip(db,c,tr,canonical_segment(tr,{}));prices=[seat['fare'] for seat in q['seats'] if seat['available'] and seat['fare'] is not None]
                if not prices:continue
                key=(q['boardingPoint'],q['dropPoint']);r=routes.setdefault(key,{'origin':key[0],'destination':key[1],'fare':min(prices),'departures':0})
                r['fare']=min(r['fare'],min(prices));r['departures']+=1
            except HTTPException:continue
        agencies=[]
        for agency in rows(db,c.id,'agencies'):
            if agency.get('active') is False:continue
            out=env['agency_public_info'](db,c.id,agency.get('name',''))
            phone=str(agency.get('phone') or c.phone or '')
            agencies.append({k:out.get(k,'') for k in ('name','city','address','pickupDirections','mapsUrl')}|{'id':agency['id'],'phone':phone})
        return {'version':'1.3.0','company':c.name,'phone':c.phone,'cities':sorted(cities),'routes':list(routes.values())[:12],'agencies':agencies,'paymentEnabled':payment_enabled(db,c),'directPaymentEnabled':payment_enabled(db,c) and bool((c.settings or {}).get('yengaDirectEnabled')),'walletEnabled':wallet_enabled(c,db),'loyaltyEnabled':loyalty_policy(c).enabled,'currency':'XOF'}
    def safe_stops(tr):
        try:return journey_stops(tr)
        except HTTPException:return []

    @app.get('/api/v2/passenger/trips')
    def search(origin:str,destination:str,date:str,category:Literal['adult','child']='adult',db=Depends(session)):
        c=company(db)
        try:datetime.strptime(date,'%Y-%m-%d')
        except ValueError:raise HTTPException(422,'Date invalide') from None
        result=[]
        for tr in rows(db,c.id,'ticket_trips'):
            if not str(tr.get('departureAt','')).startswith(date):continue
            try:result.append(quote_trip(db,c,tr,{**canonical_segment(tr,{'boardingPoint':origin,'dropPoint':destination}),'passengerCategory':category}))
            except HTTPException:continue
        return {'trips':sorted(result,key=lambda t:t['departureAt'])[:100]}

    @app.post('/api/v2/passenger/register')
    def register(req:Credentials,db=Depends(session)):
        c=company(db,True);email=req.email.strip().casefold()
        if '@' not in email or '.' not in email.rsplit('@',1)[-1] or not req.name.strip():raise HTTPException(422,'Nom et adresse e-mail valides requis')
        # Public registration cannot claim or reveal staff customer records by telephone.
        if any(a['email']==email for a in rows(db,c.id,'passenger_accounts')):raise HTTPException(409,'Ce compte existe déjà. Connectez-vous.')
        salt=secrets.token_hex(16);digest=hashlib.pbkdf2_hmac('sha256',req.password.encode(),salt.encode(),210000).hex()
        a=put(db,c.id,'passenger_accounts',{'id':str(uuid.uuid4()),'email':email,'name':req.name.strip(),'phone':req.phone.strip(),'salt':salt,'passwordHash':digest,'createdAt':now().isoformat()})
        return new_session(db,c,a)

    @app.post('/api/v2/passenger/login')
    def login(req:Credentials,db=Depends(session)):
        c=company(db,True);email=req.email.strip().casefold();key=hashlib.sha256(email.encode()).hexdigest()
        try:limit=get(db,c.id,'passenger_login_limits',key)
        except HTTPException:limit={'id':key,'failures':0,'until':now().isoformat()}
        if limit['until']>now().isoformat() and limit['failures']>=8:raise HTTPException(429,'Trop de tentatives. Réessayez dans quinze minutes.')
        a=next((a for a in rows(db,c.id,'passenger_accounts') if a['email']==email),None)
        digest=hashlib.pbkdf2_hmac('sha256',req.password.encode(),(a['salt'] if a else 'invalid-account-salt').encode(),210000).hex()
        if not a or not hmac.compare_digest(digest,a['passwordHash']):
            put(db,c.id,'passenger_login_limits',{'id':key,'failures':(limit['failures'] if limit['until']>now().isoformat() else 0)+1,'until':(now()+timedelta(minutes=15)).isoformat()});db.commit();raise HTTPException(401,'Adresse ou mot de passe incorrect')
        put(db,c.id,'passenger_login_limits',{'id':key,'failures':0,'until':now().isoformat()})
        return new_session(db,c,a)

    @app.get('/api/v2/passenger/me')
    def me(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);return profile(account(db,c,authorization))

    @app.post('/api/v2/passenger/logout')
    def logout(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);account(db,c,authorization);key=hashlib.sha256(authorization.removeprefix('Bearer ').encode()).hexdigest();s=get(db,c.id,'passenger_sessions',key);put(db,c.id,'passenger_sessions',{**s,'revoked':True});db.commit();return {'ok':True}

    @app.get('/api/v2/passenger/wallet/card')
    def read_card(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization);require_wallet(c,db);return {'card':card_public(card_for(db,c,a))}
    @app.post('/api/v2/passenger/wallet/card')
    def create_card(req:CardSetup,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);require_wallet(c,db);wallet_password(db,c,a,req.password)
        existing=card_for(db,c,a)
        if existing:raise HTTPException(409,'Bloquez votre ancienne carte avant d’en créer une autre')
        salt=secrets.token_hex(16);ident=str(uuid.uuid4())
        card=put(db,c.id,'passenger_wallet_cards',{'id':ident,'accountId':a['id'],'code':'YP-'+secrets.token_hex(10).upper(),'active':True,'tagLinked':False,'pinSalt':salt,'pinHash':hashlib.pbkdf2_hmac('sha256',req.pin.encode(),salt.encode(),210000).hex(),'createdAt':now().isoformat()})
        db.commit();return {'card':card_public(card)}
    @app.post('/api/v2/passenger/wallet/card/pair')
    def pair_card(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);require_wallet(c,db);card=card_for(db,c,a)
        if not card or card.get('tagLinked'):raise HTTPException(409,'Carte virtuelle active non associée requise')
        card=put(db,c.id,'passenger_wallet_cards',{**card,'pairingCode':secrets.token_urlsafe(24),'pairingExpiresAt':(now()+timedelta(minutes=10)).isoformat()});db.commit();return {'card':card_public(card)}
    @app.post('/api/v2/passenger/wallet/card/block')
    def block_card(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);require_wallet(c,db);card=card_for(db,c,a)
        if card:put(db,c.id,'passenger_wallet_cards',{**card,'active':False,'pairingCode':'','blockedAt':now().isoformat()})
        db.commit();return {'card':None}
    @app.post('/api/v2/passenger-admin/wallet/link')
    def link_card(req:CardLink,token=Depends(env['read_token']),db=Depends(session)):
        c,u=wallet_staff(db,token);tag=req.tag.strip().upper()
        if tag.startswith('YP-'):raise HTTPException(422,'Identifiant physique invalide')
        card=next((x for x in rows(db,c.id,'passenger_wallet_cards') if x.get('active') and not x.get('tagLinked') and x.get('pairingCode')==req.pairingCode and str(x.get('pairingExpiresAt',''))>now().isoformat()),None)
        if not card:raise HTTPException(409,'Code d’association expiré ou invalide')
        if any(x.get('tag')==tag for x in rows(db,c.id,'passenger_wallet_cards')):raise HTTPException(409,'Cette carte physique a déjà été attribuée')
        put(db,c.id,'passenger_wallet_cards',{**card,'tag':tag,'tagLinked':True,'pairingCode':'','linkedBy':u.id,'linkedAt':now().isoformat()});db.commit();return {'ok':True}
    @app.post('/api/v2/passenger-admin/wallet/lookup')
    def counter_lookup(req:CardProof,token=Depends(env['read_token']),db=Depends(session)):
        c,u=wallet_staff(db,token);a=staff_card_account(db,c,req);db.commit();return {'name':a['name'],'phone':a['phone'],'balance':wallet_view(db,c,a)['balance']}
    @app.post('/api/v2/passenger-admin/wallet/topup')
    def counter_topup(req:CounterTopup,token=Depends(env['read_token']),db=Depends(session)):
        c,u=wallet_staff(db,token);a=staff_card_account(db,c,req);ident='cash-'+req.id
        old=db.get(Entity,{'company_id':c.id,'entity_type':'passenger_wallet_cash_topups','entity_id':ident})
        if old:
            if old.payload.get('accountId')!=a['id'] or old.payload.get('amount')!=req.amount or old.payload.get('paymentMethod')!=req.paymentMethod or old.payload.get('reference')!=req.reference:raise HTTPException(409,'Référence utilisée')
            db.commit();return {'balance':wallet_view(db,c,a)['balance'],'id':ident}
        if any(x.get('reference')==req.reference and x.get('paymentMethod')==req.paymentMethod for x in rows(db,c.id,'passenger_wallet_cash_topups')):raise HTTPException(409,'Référence de versement déjà utilisée')
        pending=sum(x['amount'] for x in rows(db,c.id,'passenger_wallet_topups') if x.get('accountId')==a['id'] and x.get('status')!='Créditée')
        if wallet_view(db,c,a)['balance']+pending+req.amount>200000:raise HTTPException(409,'Plafond du portefeuille test atteint')
        at=now().isoformat();put(db,c.id,'passenger_wallet_entries',{'id':ident,'accountId':a['id'],'delta':req.amount,'kind':'Recharge guichet (test)','reference':req.reference,'createdAt':at})
        put(db,c.id,'passenger_wallet_cash_topups',{'id':ident,'accountId':a['id'],'amount':req.amount,'paymentMethod':req.paymentMethod,'reference':req.reference,'status':'Créditée','createdBy':u.id,'agency':u.agency,'createdAt':at});db.commit();return {'balance':wallet_view(db,c,a)['balance'],'id':ident}
    @app.post('/api/v2/passenger-admin/wallet/book')
    def counter_book(req:CounterWalletBooking,token=Depends(env['read_token']),db=Depends(session)):
        from .permissions import allowed
        c,u=wallet_staff(db,token)
        if not allowed(u,'tickets.sell'):raise HTTPException(403,'Droits de vente requis')
        a=staff_card_account(db,c,req)
        return spend_credit(db,c,a,req,u,'YAM PASS')
    @app.get('/api/v2/passenger/loyalty')
    def loyalty(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization);return loyalty_state(db,c,a)
    @app.post('/api/v2/passenger/loyalty/redeem')
    def redeem(req:LoyaltyRedeem,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);cfg=loyalty_policy(c)
        if not cfg.enabled:raise HTTPException(403,'Programme fidélité désactivé')
        wallet_password(db,c,a,req.password);ident='redeem-'+req.id
        existing=db.get(Entity,{'company_id':c.id,'entity_type':'passenger_loyalty_entries','entity_id':ident})
        if existing:
            if existing.payload.get('accountId')!=a['id'] or existing.payload.get('pointsDelta')!=-req.points:raise HTTPException(409,'Référence utilisée')
            db.commit();return loyalty_state(db,c,a)
        if loyalty_state(db,c,a)['points']<req.points:raise HTTPException(409,'Points insuffisants')
        put(db,c.id,'passenger_loyalty_entries',{'id':ident,'accountId':a['id'],'pointsDelta':-req.points,'creditDelta':req.points*cfg.valuePerPoint,'kind':'Conversion en crédit transport','createdAt':now().isoformat()});db.commit();return loyalty_state(db,c,a)
    @app.post('/api/v2/passenger/loyalty/book')
    def loyalty_book(req:WalletBooking,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization)
        if not loyalty_policy(c).enabled:raise HTTPException(403,'Programme fidélité désactivé')
        wallet_password(db,c,a,req.password);actor=SimpleNamespace(id='passenger:'+a['id'],name=a['name'],agency='Vente en ligne',role='online_sales',modules={})
        return spend_credit(db,c,a,req,actor,'Fidélité')
    @app.get('/api/v2/passenger-admin/loyalty-settings')
    def get_loyalty_settings(token=Depends(env['read_token']),db=Depends(session)):
        from .permissions import allowed
        c,u=env['resolve_company_user'](token,db)
        if not allowed(u,'settings.manage'):raise HTTPException(403,'Droits administrateur requis')
        return loyalty_policy(c).model_dump()
    @app.put('/api/v2/passenger-admin/loyalty-settings')
    def set_loyalty_settings(req:LoyaltySettings,token=Depends(env['read_token']),db=Depends(session)):
        from .permissions import allowed
        lock_company(db,Company,token.get('cid'));c,u=env['resolve_company_user'](token,db)
        if not allowed(u,'settings.manage'):raise HTTPException(403,'Droits administrateur requis')
        if req.pointsPer1000*req.valuePerPoint>1000:raise HTTPException(422,'La récompense ne peut dépasser le montant payé')
        c.settings={**(c.settings or {}),'passengerLoyalty':req.model_dump()};db.commit();return req.model_dump()
    @app.get('/api/v2/passenger/wallet')
    def wallet(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization);require_wallet(c,db);return wallet_view(db,c,a)

    @app.post('/api/v2/passenger/wallet/topups')
    def topup(req:WalletTopup,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);require_wallet(c,db)
        ident='wallet-'+req.id
        try:o=get(db,c.id,'passenger_wallet_topups',ident)
        except HTTPException:o=None
        if o:
            if o['accountId']!=a['id'] or o['amount']!=req.amount:raise HTTPException(409,'Référence de recharge déjà utilisée')
            return wallet_view(db,c,a)
        # Bound test exposure. Include open or ambiguous topups; never silently create another intent.
        view=wallet_view(db,c,a)
        outstanding=sum(x['amount'] for x in rows(db,c.id,'passenger_wallet_topups') if x.get('accountId')==a['id'] and x.get('status')!='Créditée')
        if view['balance']+outstanding+req.amount>200000:raise HTTPException(409,'Plafond du portefeuille de test atteint')
        o=put(db,c.id,'passenger_wallet_topups',{'id':ident,'accountId':a['id'],'amount':req.amount,'status':'Préparation','merchantRef':(c.settings or {}).get('yengaMerchantRef') or 'legacy','createdAt':now().isoformat()});db.commit()
        try:
            intent=provider(db,c,'create',ident,req.amount,'Recharge YAM PASS (test)',version=o['merchantRef']);iid=yengapay.intent_id(intent);url=yengapay.checkout_url(intent)
            if not iid:raise HTTPException(502,'Identifiant de paiement manquant')
        except HTTPException:
            lock_company(db,Company,c.id);db.expire_all();o=get(db,c.id,'passenger_wallet_topups',ident)
            put(db,c.id,'passenger_wallet_topups',{**o,'status':'À vérifier'});db.commit();raise
        lock_company(db,Company,c.id);db.expire_all();o=get(db,c.id,'passenger_wallet_topups',ident)
        put(db,c.id,'passenger_wallet_topups',{**o,'status':'En attente','intentId':iid,'checkoutUrl':url});db.commit();return wallet_view(db,c,a)

    @app.post('/api/v2/passenger/wallet/topups/{ident}/verify')
    def verify_topup(ident:str,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization);require_wallet(c,db);o=get(db,c.id,'passenger_wallet_topups',ident)
        if o['accountId']!=a['id']:raise HTTPException(404,'Recharge introuvable')
        if o['status']=='Créditée':return wallet_view(db,c,a)
        if not o.get('intentId'):raise HTTPException(409,'Recharge à vérifier avec la compagnie')
        if not yengapay.verified_paid(provider(db,c,'retrieve',o['intentId'],version=o.get('merchantRef','legacy')),o):return wallet_view(db,c,a)
        lock_company(db,Company,c.id);db.expire_all();o=get(db,c.id,'passenger_wallet_topups',ident)
        if o['status']!='Créditée':
            put(db,c.id,'passenger_wallet_entries',{'id':'credit-'+ident,'accountId':a['id'],'delta':o['amount'],'kind':'Recharge','reference':ident,'createdAt':now().isoformat()})
            put(db,c.id,'passenger_wallet_topups',{**o,'status':'Créditée','checkoutUrl':'','creditedAt':now().isoformat()})
        db.commit();return wallet_view(db,c,a)

    def spend_credit(db,c,a,req,actor,method):
        try:existing=get(db,c.id,'passenger_orders',req.id)
        except HTTPException:existing=None
        if existing:
            if existing['accountId']!=a['id'] or existing.get('walletPayment')!=(method=='YAM PASS') or existing.get('loyaltyPayment')!=(method=='Fidélité') or existing['tripId']!=req.tripId or existing['seat']!=req.seat:raise HTTPException(409,'Référence déjà utilisée')
            db.commit();return public_order(db,c,existing)
        tr=get(db,c.id,'ticket_trips',req.tripId);payload=req.model_dump(exclude={'password','pin','cardCode'})
        segment=canonical_segment(tr,payload);segment['passengerCategory']=req.passengerCategory
        quote=quote_trip(db,c,tr,segment);seat=next((x for x in quote['seats'] if x['label']==req.seat and x['available']),None)
        if not seat:raise HTTPException(409,'Place indisponible')
        amount=seat['fare'];wallet=method=='YAM PASS'
        balance=wallet_view(db,c,a)['balance'] if wallet else loyalty_state(db,c,a)['credit']
        if balance<amount:raise HTTPException(409,'Solde transport insuffisant')
        pnr='YT-'+secrets.token_hex(12).upper()
        ticket={'id':'online-'+req.id,'pnr':pnr,'tripId':req.tripId,'seat':req.seat,**segment,'passengerName':req.passengerName,'phone':req.phone,'fare':amount,'paid':amount,'paymentMethod':method,'paymentReference':req.id}
        result=env['passenger_issue_ticket'](ConfirmRequest(ticket=ticket),c,actor,db,wallet_authorized=True)
        at=now().isoformat()
        if wallet:put(db,c.id,'passenger_wallet_entries',{'id':'debit-'+req.id,'accountId':a['id'],'delta':-amount,'kind':'Billet','reference':pnr,'createdAt':at})
        else:put(db,c.id,'passenger_loyalty_entries',{'id':'spend-'+req.id,'accountId':a['id'],'pointsDelta':0,'creditDelta':-amount,'kind':'Billet','reference':pnr,'createdAt':at})
        order=put(db,c.id,'passenger_orders',{'id':req.id,**payload,**segment,'accountId':a['id'],'pnr':pnr,'amount':amount,'status':'Billet confirmé','walletPayment':wallet,'loyaltyPayment':not wallet,'ticketId':result['ticket']['id'],'departureAt':tr['departureAt'],'createdAt':at,'paidAt':at})
        if wallet:loyalty_earn(db,c,a,order)
        db.commit();return public_order(db,c,order)
    @app.post('/api/v2/passenger/wallet/book')
    def wallet_book(req:WalletBooking,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);require_wallet(c,db);wallet_password(db,c,a,req.password)
        actor=SimpleNamespace(id='passenger:'+a['id'],name=a['name'],agency='Vente en ligne',role='online_sales',modules={})
        return spend_credit(db,c,a,req,actor,'YAM PASS')

    @app.get('/api/v2/passenger/orders')
    def orders(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization)
        return {'orders':[public_order(db,c,o) for o in sorted(rows(db,c.id,'passenger_orders'),key=lambda o:o['createdAt'],reverse=True) if o['accountId']==a['id']]}

    @app.post('/api/v2/passenger/orders')
    def book(req:Booking,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization)
        try:existing=get(db,c.id,'passenger_orders',req.id)
        except HTTPException:existing=None
        if existing:
            if existing['accountId']!=a['id']:raise HTTPException(404,'Commande introuvable')
            return public_order(db,c,existing)
        if not payment_enabled(db,c):raise HTTPException(503,'Le paiement en ligne sera disponible après activation par la compagnie.')
        tr=get(db,c.id,'ticket_trips',req.tripId);segment=canonical_segment(tr,req.model_dump());segment['passengerCategory']=req.passengerCategory
        quote=quote_trip(db,c,tr,segment);seat=next((s for s in quote['seats'] if s['label']==req.seat),None)
        if not seat or not seat['available']:raise HTTPException(409,'Ce siège vient d’être pris. Choisissez une autre place.')
        expires=min(now()+timedelta(minutes=15),departure(tr));hold_id='passenger-'+req.id
        put(db,c.id,'ticket_holds',{'id':hold_id,'tripId':req.tripId,'seat':req.seat,**segment,'status':'Bloquée','expiresAt':expires.isoformat(),'createdBy':'passenger:'+a['id'],'deviceId':req.id})
        o=put(db,c.id,'passenger_orders',{'id':req.id,**req.model_dump(exclude={'id'}),**segment,'accountId':a['id'],'pnr':'YT-'+secrets.token_hex(12).upper(),'amount':seat['fare'],'status':'Préparation du paiement','merchantRef':(c.settings or {}).get('yengaMerchantRef') or 'legacy','expiresAt':expires.isoformat(),'departureAt':tr['departureAt'],'holdId':hold_id,'createdAt':now().isoformat()});db.commit()
        try:
            direct=None
            if (c.settings or {}).get('yengaDirectEnabled'):
                direct=provider(db,c,'direct_init',req.id,o['amount'],segment['boardingPoint']+' → '+segment['dropPoint'],version=o['merchantRef']);iid=direct['intentId'];url=''
            else:
                intent=provider(db,c,'create',req.id,o['amount'],segment['boardingPoint']+' → '+segment['dropPoint'],version=o['merchantRef']);iid=yengapay.intent_id(intent);url=yengapay.checkout_url(intent)
            if not iid:raise HTTPException(502,'Identifiant du paiement manquant')
        except HTTPException:
            lock_company(db,Company,c.id);o=get(db,c.id,'passenger_orders',req.id);put(db,c.id,'passenger_orders',{**o,'status':'À vérifier','message':'La création du paiement n’a pas pu être confirmée. Contactez la compagnie avec cette référence avant tout nouveau paiement.'});db.commit();raise
        lock_company(db,Company,c.id);o=get(db,c.id,'passenger_orders',req.id);o=put(db,c.id,'passenger_orders',{**o,'intentId':iid,'checkoutUrl':url,'status':'En attente du paiement',**({'direct':direct} if direct else {})});db.commit();return public_order(db,c,o)

    @app.post('/api/v2/passenger/orders/{order_id}/direct')
    def direct_payment(order_id:str,req:DirectPaymentAction,authorization:str=Header(default=''),db=Depends(session)):
        import re
        c=company(db,True);a=account(db,c,authorization);db.expire_all();o=get(db,c.id,'passenger_orders',order_id)
        if o['accountId']!=a['id']:raise HTTPException(404,'Commande introuvable')
        d=o.get('direct') or {}
        if o.get('ticketId') or not d or o.get('status')!='En attente du paiement' or not payment_enabled(db,c):raise HTTPException(409,'Commande non disponible')
        expiry=min(datetime.fromisoformat(d['expiresAt']),datetime.fromisoformat(o['expiresAt']))
        if expiry<=now():raise HTTPException(409,'Paiement expiré : vérifiez la commande')
        raw=re.sub(r'[\s-]','',req.phone)
        if not re.fullmatch(r'(?:\+226|226)?[0-9]{8}',raw):raise HTTPException(422,'Numéro burkinabè invalide')
        phone='+226'+raw[-8:];digest=hashlib.sha256(phone.encode()).hexdigest()
        op=next((x for x in d['operators'] if x['code']==req.operatorCode),None)
        if not op or op['totalAmount']!=req.expectedTotal:raise HTTPException(422,'Opérateur ou montant incorrect')
        phase=d['phase'];flow=op['flow']
        if req.action=='otp':
            if flow!='TWO_STEP' or phase!='READY' or req.otp:raise HTTPException(409,'Demande déjà en cours')
            next_phase='OTP_SENDING'
        else:
            valid=(flow=='PUSH' and phase=='READY' and not req.otp) or (flow=='ONE_STEP' and phase=='READY' and re.fullmatch(r'[0-9]{4,10}',req.otp)) or (flow=='TWO_STEP' and phase=='OTP_READY' and d.get('operatorCode')==req.operatorCode and d.get('phoneHash')==digest and re.fullmatch(r'[0-9]{4,10}',req.otp))
            if not valid:raise HTTPException(409,'Code ou étape de validation incorrecte')
            next_phase='PAY_SUBMITTED'
        # Commit before the provider call: a timeout never permits a duplicate debit.
        d={**d,'phase':next_phase,'operatorCode':req.operatorCode,'phoneHash':digest}
        o=put(db,c.id,'passenger_orders',{**o,'direct':d});db.commit()
        try:
            provider(db,c,'direct_send','send-otp' if req.action=='otp' else 'pay',o['intentId'],req.operatorCode,phone,req.otp,version=o.get('merchantRef','legacy'))
        except HTTPException:
            return public_order(db,c,o)
        if req.action=='otp':
            lock_company(db,Company,c.id);db.expire_all();o=get(db,c.id,'passenger_orders',order_id)
            if o['direct']['phase']=='OTP_SENDING':
                o=put(db,c.id,'passenger_orders',{**o,'direct':{**o['direct'],'phase':'OTP_READY'}});db.commit()
        return public_order(db,c,o)

    def verify_order(db,c,a,o):
        if o.get('ticketId') or o.get('status')=='Paiement reçu · assistance requise':return public_order(db,c,o)
        if not o.get('intentId'):raise HTTPException(409,'Paiement à vérifier par la compagnie avec la référence de commande')
        if o.get('direct') and o['direct'].get('phase')!='PAY_SUBMITTED':return public_order(db,c,o)
        data=provider(db,c,'retrieve',o['intentId'],version=o.get('merchantRef','legacy'))
        if not (yengapay.direct_verified_paid(data,o) if o.get('direct') else yengapay.verified_paid(data,o)):return public_order(db,c,o)
        lock_company(db,Company,c.id);db.expire_all();o=get(db,c.id,'passenger_orders',o['id'])
        if o.get('ticketId'):return public_order(db,c,o)
        actor=SimpleNamespace(id='passenger:'+a['id'],name=a['name'],agency='Vente en ligne',role='online_sales',modules={})
        t={'id':'online-'+o['id'],'pnr':o['pnr'],'tripId':o['tripId'],'seat':o['seat'],'boardingPoint':o['boardingPoint'],'dropPoint':o['dropPoint'],'passengerCategory':o['passengerCategory'],'passengerName':o['passengerName'],'phone':o['phone'],'fare':o['amount'],'paid':o['amount'],'paymentMethod':'YengaPay','paymentReference':o['intentId']}
        try:
            # An expired hold must not take precedence over a subsequent counter sale.
            # Seat/fare/status are checked again by the same atomic staff booking rule.
            with db.begin_nested():
                h=get(db,c.id,'ticket_holds',o['holdId'])
                if not active(h):put(db,c.id,'ticket_holds',{**h,'status':'Libérée'})
                result=env['passenger_issue_ticket'](ConfirmRequest(ticket=t,holdId=o['holdId'] if active(h) else ''),c,actor,db)
                o=put(db,c.id,'passenger_orders',{**o,'status':'Billet confirmé','ticketId':result['ticket']['id'],'paidAt':now().isoformat()});loyalty_earn(db,c,a,o)
        except HTTPException:
            o=put(db,c.id,'passenger_orders',{**o,'status':'Paiement reçu · assistance requise','message':'Paiement reçu. Votre place nécessite une vérification par la compagnie. Ne payez pas une seconde fois.'})
        db.commit();return public_order(db,c,o)

    @app.post('/api/v2/passenger/orders/{order_id}/verify')
    def verify(order_id:str,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization);o=get(db,c.id,'passenger_orders',order_id)
        if o['accountId']!=a['id']:raise HTTPException(404,'Commande introuvable')
        return verify_order(db,c,a,o)

    def staff_access(db,token,payment=False):
        from .permissions import allowed
        c,u=env['resolve_company_user'](token,db)
        if not allowed(u,'reports.view') or (payment and not allowed(u,'tickets.payment')):raise HTTPException(403,'Action non autorisée')
        return c,u

    @app.get('/api/v2/passenger-admin/orders')
    def staff_orders(token=Depends(env['read_token']),db=Depends(session)):
        c,u=staff_access(db,token)
        fields=('id','amount','status','passengerName','phone','boardingPoint','dropPoint','departureAt','seat','intentId','ticketId','message','createdAt')
        return {'orders':[{k:o.get(k) for k in fields} for o in sorted(rows(db,c.id,'passenger_orders'),key=lambda o:o['createdAt'],reverse=True)[:200]]}

    @app.post('/api/v2/passenger-admin/orders/{order_id}/verify')
    def staff_verify(order_id:str,token=Depends(env['read_token']),db=Depends(session)):
        c,u=staff_access(db,token,True);o=get(db,c.id,'passenger_orders',order_id);a=get(db,c.id,'passenger_accounts',o['accountId'])
        return verify_order(db,c,a,o)

    def valid_birthdate(value):
        if not value:return ''
        try:d=datetime.strptime(value,'%Y-%m-%d').date()
        except ValueError:raise HTTPException(422,'Date de naissance invalide') from None
        if d>now().date() or d.year<1900:raise HTTPException(422,'Date de naissance invalide')
        return value

    @app.put('/api/v2/passenger/me')
    def edit_profile(req:ProfileEdit,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization)
        a=put(db,c.id,'passenger_accounts',{**a,'name':req.name.strip(),'phone':req.phone.strip()});db.commit();return profile(a)

    @app.post('/api/v2/passenger/password')
    def edit_password(req:PasswordEdit,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization)
        digest=hashlib.pbkdf2_hmac('sha256',req.currentPassword.encode(),a['salt'].encode(),210000).hex()
        if not hmac.compare_digest(digest,a['passwordHash']):raise HTTPException(403,'Mot de passe actuel incorrect')
        salt=secrets.token_hex(16);put(db,c.id,'passenger_accounts',{**a,'salt':salt,'passwordHash':hashlib.pbkdf2_hmac('sha256',req.newPassword.encode(),salt.encode(),210000).hex()})
        current=hashlib.sha256(authorization.removeprefix('Bearer ').encode()).hexdigest()
        for sess in rows(db,c.id,'passenger_sessions'):
            if sess['accountId']==a['id'] and sess['id']!=current:put(db,c.id,'passenger_sessions',{**sess,'revoked':True})
        db.commit();return {'ok':True}

    @app.get('/api/v2/passenger/travellers')
    def travellers(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization)
        return {'travellers':a.get('travellers',[])}

    @app.put('/api/v2/passenger/travellers/{traveller_id}')
    def save_traveller(traveller_id:str,req:Traveller,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization)
        if req.id!=traveller_id:raise HTTPException(422,'Référence du voyageur invalide')
        item=req.model_dump();item['birthDate']=valid_birthdate(item['birthDate']);items=[x for x in a.get('travellers',[]) if x['id']!=req.id]
        if len(items)>=12:raise HTTPException(422,'Douze voyageurs maximum par compte')
        items.append(item);put(db,c.id,'passenger_accounts',{**a,'travellers':items});db.commit();return {'travellers':items}

    @app.delete('/api/v2/passenger/travellers/{traveller_id}')
    def delete_traveller(traveller_id:str,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);items=[x for x in a.get('travellers',[]) if x['id']!=traveller_id]
        put(db,c.id,'passenger_accounts',{**a,'travellers':items});db.commit();return {'travellers':items}

    @app.get('/api/v2/passenger/favourites')
    def favourites(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization);return {'favourites':a.get('favourites',[])}

    @app.post('/api/v2/passenger/favourites')
    def favourite(req:Favourite,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization);segment=None
        for tr in rows(db,c.id,'ticket_trips'):
            try:segment=canonical_segment(tr,{'boardingPoint':req.origin,'dropPoint':req.destination});break
            except HTTPException:continue
        if not segment:raise HTTPException(422,'Cette ligne ne fait pas partie du réseau')
        item={'origin':segment['boardingPoint'],'destination':segment['dropPoint']};items=a.get('favourites',[])
        items=[x for x in items if x!=item] if item in items else [*items,item]
        if len(items)>20:raise HTTPException(422,'Vingt trajets favoris maximum')
        put(db,c.id,'passenger_accounts',{**a,'favourites':items});db.commit();return {'favourites':items}

    @app.get('/api/v2/passenger/requests')
    def requests(authorization:str=Header(default=''),db=Depends(session)):
        c=company(db);a=account(db,c,authorization)
        return {'requests':[r for r in rows(db,c.id,'passenger_requests') if r['accountId']==a['id']]}

    @app.post('/api/v2/passenger/requests')
    def service_request(req:ServiceRequest,authorization:str=Header(default=''),db=Depends(session)):
        c=company(db,True);a=account(db,c,authorization)
        if req.orderId:
            o=get(db,c.id,'passenger_orders',req.orderId)
            if o['accountId']!=a['id']:raise HTTPException(404,'Commande introuvable')
        existing=next((r for r in rows(db,c.id,'passenger_requests') if r['id']==req.id),None)
        if existing:
            if existing['accountId']!=a['id']:raise HTTPException(404,'Demande introuvable')
            return existing
        if sum(r['accountId']==a['id'] and r['status']!='Clôturée' for r in rows(db,c.id,'passenger_requests'))>=10:raise HTTPException(429,'Vous avez déjà dix demandes en cours')
        item=put(db,c.id,'passenger_requests',{**req.model_dump(),'accountId':a['id'],'passengerName':a['name'],'phone':a.get('phone',''),'status':'Reçue','createdAt':now().isoformat(),'reply':''});db.commit();return item

    @app.get('/api/v2/passenger-admin/requests')
    def staff_requests(token=Depends(env['read_token']),db=Depends(session)):
        c,u=staff_access(db,token);return {'requests':sorted(rows(db,c.id,'passenger_requests'),key=lambda r:r['createdAt'],reverse=True)[:200]}

    @app.put('/api/v2/passenger-admin/requests/{request_id}')
    def staff_reply(request_id:str,req:RequestReply,token=Depends(env['read_token']),db=Depends(session)):
        c,u=staff_access(db,token,True);lock_company(db,Company,c.id);r=get(db,c.id,'passenger_requests',request_id)
        r=put(db,c.id,'passenger_requests',{**r,**req.model_dump(),'repliedAt':now().isoformat()});db.commit();return r

    @app.get('/api/v2/passenger/shipments/{code}')
    def shipment_status(code:str,db=Depends(session)):
        c=company(db)
        if len(code)>120:raise HTTPException(422,'Référence invalide')
        idx=db.get(env['ShipmentIndexV3'],{'company_id':c.id,'code':code.strip().upper()})
        if not idx:raise HTTPException(404,'Envoi introuvable. Vérifiez la référence sur votre reçu.')
        source=idx.public_payload or {}
        return {k:source.get(k,'') for k in ('code','status','origin','destination','createdAt','updatedAt')}

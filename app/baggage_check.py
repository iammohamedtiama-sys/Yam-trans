"""Server-confirmed baggage handover and exit checks (company scoped)."""
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from .permissions import allowed
from .transport import lock_company

ARRIVED = {'Arrivé', 'En magasin', 'Sorti du magasin', 'Sorti de la gare', 'Retiré'}
PROTECTED = {'En magasin', 'Sorti du magasin', 'Sorti de la gare'}

class Check(BaseModel):
    code: str = Field(min_length=1, max_length=120)
    receiptCode: str = Field(default='', max_length=120)
    tripId: str = Field(default='', max_length=120)

def next_status(item, stage):
    status = item.get('status')
    unaccompanied = item.get('baggageType') == 'unaccompanied'
    if item.get('cancelled') or status in {'Annulé','Retiré','Sorti de la gare'}:
        raise HTTPException(409, 'Bagage annulé, déjà retiré ou sorti')
    if stage == 'arrival':
        if status not in {'Chargé','En transit'}:
            raise HTTPException(409, 'Contrôlez d’abord le chargement du bagage')
        return 'En magasin' if unaccompanied else 'Arrivé'
    if stage == 'warehouse':
        if not unaccompanied or status not in {'En magasin','Arrivé'}:
            raise HTTPException(409, 'Seul un bagage non accompagné réceptionné peut sortir du magasin')
        return 'Sorti du magasin'
    if stage == 'gate':
        if (unaccompanied and status != 'Sorti du magasin') or (not unaccompanied and status != 'Arrivé'):
            raise HTTPException(409, 'Bagage non autorisé à sortir : vérifiez la réception et, si nécessaire, le magasin')
        return 'Sorti de la gare'
    raise HTTPException(422, 'Étape inconnue')

def install(app, env):
    Entity, Company = env['EntityV3'], env['Company']
    session, auth, now = env['db_session'], env['read_token'], env['utcnow']
    @app.post('/api/v2/baggage/check/{stage}')
    def check(stage: str, req: Check, token=Depends(auth), db=Depends(session)):
        lock_company(db, Company, token.get('cid'))
        c,u = env['resolve_company_user'](token, db)
        right = {'arrival':'baggage.receive','warehouse':'baggage.deliver','gate':'baggage.gate'}.get(stage)
        if not right or not (c.settings or {}).get('modules',{}).get('baggage',True) or not allowed(u,right):
            raise HTTPException(403,'Action bagage non autorisée')
        code=req.code.strip().upper()
        if stage != 'arrival' and code != req.receiptCode.strip().upper():
            raise HTTPException(422,'Le reçu client et l’étiquette doivent correspondre')
        rows=db.scalars(select(Entity).where(Entity.company_id==c.id,Entity.entity_type=='ticket_baggage',Entity.deleted.is_(False))).all()
        matches=[row for row in rows if str((row.payload or {}).get('code','')).strip().upper()==code]
        if len(matches)!=1:
            raise HTTPException(404 if not matches else 409,'Bagage introuvable ou code non unique')
        row=matches[0];item=dict(row.payload)
        if req.tripId and item.get('tripId')!=req.tripId:raise HTTPException(409,'Ce bagage ne figure pas sur le manifeste sélectionné')
        if u.role not in {'admin','company_admin','superuser'} and u.agency not in {item.get('destination'),'Toutes'}:
            raise HTTPException(403,'Le contrôle doit être réalisé dans l’agence de destination')
        status=next_status(item,stage);at=now().isoformat()
        event={'status':status,'at':at,'userId':u.id,'agency':u.agency,'stage':stage}
        item.update(status=status,updatedAt=at,events=[*(item.get('events') or []),event],_serverVersion=row.version+1)
        if stage=='arrival':item.update(arrivedAt=at,arrivedBy=u.id)
        elif stage=='warehouse':item.update(warehouseReleasedAt=at,warehouseReleasedBy=u.id)
        else:item.update(withdrawnAt=at,withdrawnBy=u.id,gateExitedAt=at,gateExitedBy=u.id)
        row.payload=item;row.version+=1;row.updated_at=now()
        db.commit()
        return item

    @app.post('/api/v2/courier/manifests/{ident}/receive')
    def receive_courier(ident: str, req: Check, token=Depends(auth), db=Depends(session)):
        lock_company(db,Company,token.get('cid'));c,u=env['resolve_company_user'](token,db)
        if not allowed(u,'courier.receive') or not (c.settings or {}).get('modules',{}).get('courier',True):raise HTTPException(403,'Réception courrier non autorisée')
        manifest=db.get(Entity,{'company_id':c.id,'entity_type':'manifests','entity_id':ident})
        if not manifest or manifest.deleted:raise HTTPException(404,'Bordereau introuvable')
        m=dict(manifest.payload)
        if not m.get('dispatchedAt') or m.get('arrivedAt'):raise HTTPException(409,'Bordereau non expédié ou déjà clôturé')
        if u.role not in {'admin','company_admin','superuser'} and u.agency not in {m.get('destination'),'Toutes'}:raise HTTPException(403,'Réception réservée à l’agence de destination')
        candidates=[]
        for sid in m.get('shipmentIds',[]):
            row=db.get(Entity,{'company_id':c.id,'entity_type':'shipments','entity_id':sid})
            if row and not row.deleted and str(row.payload.get('code','')).strip().upper()==req.code.strip().upper():candidates.append(row)
        if len(candidates)!=1:raise HTTPException(404,'Cet envoi ne figure pas sur ce bordereau')
        row=candidates[0];item=dict(row.payload)
        if item.get('cancelled') or item.get('status')=='Annulé':raise HTTPException(409,'Envoi annulé')
        if item.get('status') in {'Arrivé à destination','Disponible pour retrait','Livré'} and item.get('receivedAt'):return item
        if item.get('status')!='Expédié':raise HTTPException(409,'Envoi non expédié')
        at=now().isoformat()
        item.update(status='Arrivé à destination',receivedAt=at,receivedBy=u.id,updatedAt=at,
                    events=[*(item.get('events') or []),{'status':'Arrivé à destination','at':at,'userId':u.id,'agency':u.agency,'note':'Contrôle individuel du bordereau '+ident}],_serverVersion=row.version+1)
        row.payload=item;row.version+=1;row.updated_at=now();db.commit();return item

    @app.post('/api/v2/courier/manifests/{ident}/close-receipt')
    def close_courier_receipt(ident: str, token=Depends(auth), db=Depends(session)):
        lock_company(db,Company,token.get('cid'));c,u=env['resolve_company_user'](token,db)
        if not allowed(u,'courier.receive') or not (c.settings or {}).get('modules',{}).get('courier',True):raise HTTPException(403,'Réception courrier non autorisée')
        row=db.get(Entity,{'company_id':c.id,'entity_type':'manifests','entity_id':ident})
        if not row or row.deleted:raise HTTPException(404,'Bordereau introuvable')
        m=dict(row.payload)
        if u.role not in {'admin','company_admin','superuser'} and u.agency not in {m.get('destination'),'Toutes'}:raise HTTPException(403,'Réception réservée à l’agence de destination')
        if m.get('arrivedAt'):return m
        if not m.get('dispatchedAt'):raise HTTPException(409,'Bordereau non expédié')
        pending=[];count=0
        for sid in m.get('shipmentIds',[]):
            sh=db.get(Entity,{'company_id':c.id,'entity_type':'shipments','entity_id':sid})
            if not sh or sh.deleted:pending.append(sid);continue
            p=sh.payload
            if p.get('cancelled') or p.get('status')=='Annulé':continue
            count+=1
            if not p.get('receivedAt') or p.get('status') not in {'Arrivé à destination','Disponible pour retrait','Livré'}:pending.append(p.get('code',sid))
        if pending or not count:raise HTTPException(409,f'{len(pending)} dossier(s) non contrôlé(s) ; aucune arrivée globale ne sera enregistrée')
        at=now().isoformat();m.update(arrivedAt=at,arrivedBy=u.id,updatedAt=at,_serverVersion=row.version+1)
        row.payload=m;row.version+=1;row.updated_at=now();db.commit();return m

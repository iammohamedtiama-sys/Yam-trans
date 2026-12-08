"""Daily ticket cash desk snapshots; never count a manual ticket or stored-value debit as cash."""
import hashlib
from datetime import date
from decimal import Decimal
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from .permissions import allowed
from .transport import lock_company

class Closure(BaseModel):
    day:str
    agentId:str
    agency:str
    countedCash:float=Field(ge=0,le=1_000_000_000_000,allow_inf_nan=False)
    reference:str=Field(min_length=2,max_length=160)
    note:str=Field(default='',max_length=500)

def install(app,env):
    E,C,U=env['EntityV3'],env['Company'],env['AppUser']
    session,auth,now=env['db_session'],env['read_token'],env['utcnow']
    def rows(db,cid,kind):return [dict(x.payload) for x in db.scalars(select(E).where(E.company_id==cid,E.entity_type==kind,E.deleted.is_(False))).all()]
    def access(db,token,agent,agency,write=False):
        if write:lock_company(db,C,token.get('cid'))
        c,u=env['resolve_company_user'](token,db)
        if not (c.settings or {}).get('modules',{}).get('tickets') or not allowed(u,'reports.view') or (write and not allowed(u,'tickets.payment')):
            raise HTTPException(403,'Droits caisse Tickets requis')
        subject=db.get(U,agent)
        if not subject or subject.company_id!=c.id:raise HTTPException(404,'Agent introuvable dans cette société')
        if not agency or (u.role not in {'admin','company_admin','superuser'} and u.agency not in {agency,'Toutes'}):
            raise HTTPException(403,'Agence non autorisée')
        return c,u,subject
    def report(db,c,subject,agency,day):
        try:day=date.fromisoformat(day).isoformat()
        except ValueError:raise HTTPException(422,'Date invalide')
        lines=[];warnings=[]
        payments=rows(db,c.id,'ticket_payments');reservations=rows(db,c.id,'ticket_reservations')
        def belongs(p):
            return p.get('createdBy')==subject.id and (p.get('agency') or p.get('origin') or '')==agency and str(p.get('createdAt') or p.get('date') or '')[:10]==day
        def add(p,kind,amount,method=None):
            if not belongs(p):return
            value=Decimal(str(amount or 0))
            if not value.is_finite():raise HTTPException(409,'Montant invalide dans les écritures')
            if not value:return
            mode=method or p.get('paymentMethod') or 'Non renseigné'
            if mode in {'YAM PASS','Carnet prépayé','Billet manuel','YengaPay','Fidélité'}:return
            if mode=='Non renseigné':warnings.append('Mode non renseigné : '+str(p.get('pnr') or p.get('id')))
            lines.append({'id':p.get('id'),'reference':p.get('pnr') or p.get('code') or p.get('id'),'kind':kind,'amount':float(value),'mode':mode,'createdAt':p.get('createdAt')})
        for t in rows(db,c.id,'tickets'):
            if t.get('packId') or t.get('manualReference') or t.get('paymentMethod') in {'YAM PASS','YengaPay','Fidélité','Billet manuel'}:continue
            if t.get('cancelled') or t.get('status')=='Annulé':continue
            later=sum(Decimal(str(p.get('amount') or 0)) for p in payments if p.get('ticketId')==t['id'])
            deposit=sum(Decimal(str(r.get('deposit') or 0)) for r in reservations if r.get('ticketId')==t['id'] and r.get('status')=='Convertie')
            initial=Decimal(str(t.get('paid') or 0))-later-deposit
            if initial<0:
                if belongs(t):warnings.append('Encaissement initial incohérent : '+str(t.get('pnr')))
                continue
            add(t,'Vente billet',initial)
        for p in payments:add(p,'Solde billet',p.get('amount'))
        for r in reservations:
            if not r.get('deleted'):add(r,'Acompte réservation',r.get('deposit'))
        for r in rows(db,c.id,'ticket_refunds'):
            if r.get('status')=='Validé':add(r,'Remboursement',-Decimal(str(r.get('amount') or 0)))
        for e in rows(db,c.id,'expenses'):
            if e.get('tripId') and not e.get('payrollId') and not e.get('cancelled') and e.get('status')!='Annulé':add(e,'Dépense voyage',-Decimal(str(e.get('amount') or 0)))
        for x in rows(db,c.id,'passenger_wallet_cash_topups'):
            if x.get('status')=='Créditée':add(x,'Recharge YAM PASS',x.get('amount'))
        totals={}
        for line in lines:totals[line['mode']]=round(totals.get(line['mode'],0)+line['amount'],2)
        ident=hashlib.sha256((day+'|'+subject.id+'|'+agency).encode()).hexdigest()
        existing=db.get(E,{'company_id':c.id,'entity_type':'cashdesk_closures','entity_id':ident})
        return {'id':ident,'day':day,'agency':agency,'agentId':subject.id,'agentName':subject.name,'lines':sorted(lines,key=lambda p:str(p['createdAt'])),'totals':totals,'expectedCash':totals.get('Espèces',0),'warnings':warnings,'closure':dict(existing.payload) if existing else None}
    @app.get('/api/v2/management/cashdesk')
    def read(day:str,agentId:str,agency:str,token=Depends(auth),db=Depends(session)):
        c,u,subject=access(db,token,agentId,agency);return report(db,c,subject,agency,day)
    @app.post('/api/v2/management/cashdesk')
    def close(req:Closure,token=Depends(auth),db=Depends(session)):
        c,u,subject=access(db,token,req.agentId,req.agency,True);r=report(db,c,subject,req.agency,req.day)
        if r['closure']:
            old=r['closure']
            if old['reference']==req.reference and old['countedCash']==req.countedCash:return old
            raise HTTPException(409,'Arrêté déjà enregistré pour cet agent, cette agence et cette date')
        if r['warnings']:raise HTTPException(409,'Régularisez les écritures signalées avant de clôturer')
        if req.day>now().date().isoformat():raise HTTPException(422,'Date de caisse future')
        r.pop('closure');p={**r,'countedCash':req.countedCash,'difference':round(req.countedCash-r['expectedCash'],2),'reference':req.reference,'note':req.note,'closedBy':u.id,'closedByName':u.name,'closedAt':now().isoformat()}
        db.add(E(company_id=c.id,entity_type='cashdesk_closures',entity_id=p['id'],payload=p,version=1,updated_at=now(),deleted=False));db.commit();return p

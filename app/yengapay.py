"""Server-only Checkout adapter. Provider replies never define the amount due."""
import json
import os
from decimal import Decimal, InvalidOperation
from urllib import request
from urllib.parse import quote, urlsplit
from fastapi import HTTPException
from contextlib import contextmanager
from contextvars import ContextVar

MERCHANT=ContextVar('yenga_merchant',default=None)
@contextmanager
def merchant_scope(config):
    token=MERCHANT.set(config)
    try:yield
    finally:MERCHANT.reset(token)

def credentials():
    cfg=MERCHANT.get()
    if cfg is not None:return cfg
    return {'apiKey':os.getenv('YENGAPAY_API_KEY',''),'groupId':os.getenv('YENGAPAY_GROUP_ID',''),'projectId':os.getenv('YENGAPAY_PROJECT_ID',''),'base':os.getenv('YENGAPAY_BASE_URL','https://api.yengapay.com/api/v1')}

def mode():return 'sandbox' if credentials().get('base','').rstrip('/')=='https://api.sandbox.yengapay.com/api/v1' else 'production'

def test_connection():return api('GET','/project/current/{project}')

BASES={'https://api.yengapay.com/api/v1','https://api.sandbox.yengapay.com/api/v1'}

def configured():
    return all(str(credentials().get(k,'')).strip() for k in ('apiKey','groupId','projectId'))

def api(method, suffix, body=None):
    if not configured():raise HTTPException(503,'Le paiement en ligne sera disponible après activation par la compagnie.')
    cfg=credentials();base=cfg['base'].rstrip('/')
    if base not in BASES:raise HTTPException(503,'Configuration du paiement à vérifier')
    group=quote(cfg['groupId'],safe=''); project=quote(cfg['projectId'],safe='')
    url=base+'/groups/'+group+suffix.replace('{project}',project)
    req=request.Request(url,data=json.dumps(body).encode() if body is not None else None,method=method,headers={'x-api-key':cfg['apiKey'],'Content-Type':'application/json','Accept':'application/json'})
    # No redirects: an API key must never be forwarded to another host.
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs):return None
    try:
        with request.build_opener(NoRedirect).open(req,timeout=12) as reply:
            raw=reply.read(1_000_001)
            if len(raw)>1_000_000:raise ValueError()
            data=json.loads(raw)
            if not isinstance(data,dict):raise ValueError()
            return data.get('data',data) if isinstance(data.get('data',data),dict) else data
    except Exception:raise HTTPException(502,'Réponse du paiement indisponible. Vérifiez cette commande avant de recommencer.') from None

def create(reference, amount, title):
    return api('POST','/payment-intent/{project}',{'paymentAmount':amount,'reference':reference,'articles':[{'title':title,'description':'Billet de transport YAM TRANS','price':amount}]})

def retrieve(intent):
    return api('GET','/payment-intent/project/{project}/intent/'+quote(intent,safe=''))

def intent_id(data):return str(data.get('id') or data.get('paymentIntentId') or data.get('yengaPaymentIntentId') or '')

def checkout_url(data):
    url=str(data.get('checkoutPageUrlWithPaymentToken') or '')
    parsed=urlsplit(url)
    if parsed.scheme!='https' or parsed.username or parsed.password or not (parsed.hostname=='yengapay.com' or (parsed.hostname or '').endswith('.yengapay.com')):
        raise HTTPException(502,'Lien de paiement invalide. Contactez la compagnie avec la référence de commande.')
    return url

def verified_paid(data, order):
    status=str(data.get('paymentStatus') or data.get('transactionStatus') or data.get('status') or '').upper()
    if status not in {'DONE','SUCCESS','SUCCESSFUL','SUCCEEDED','CONFIRMED','PAID','COMPLETED','VALIDATED'}:return False
    try:amount=Decimal(str(data.get('paymentAmount',data.get('amount',''))))
    except InvalidOperation:raise HTTPException(409,'Montant reçu à vérifier auprès de la compagnie') from None
    if not amount.is_finite() or amount!=Decimal(str(order['amount'])) or str(data.get('reference') or '')!=order['id'] or intent_id(data)!=order['intentId'] or str(data.get('currency') or data.get('paymentCurrency') or 'XOF').upper()!='XOF':
        raise HTTPException(409,'Le paiement reçu ne correspond pas à cette commande. Contactez la compagnie.')
    return True


# Direct Payment contract ported from the Print Station direct-payment adapter.
# No redirect, no provider secret or OTP stored in the browser or order.
DIRECT_NAMES={'ORANGE':'Orange Money','MOOV':'Moov Money','TELECEL':'Telecel Money','SANKM':'Sank Money','CORISM':'Coris Money'}

def direct_init(reference, amount, title):
    from datetime import datetime, timezone
    data=api('POST','/projects/{project}/direct-payment/init',{'amount':amount,'reference':reference,'articles':[{'title':title,'description':'Billet de transport','price':amount}],'metadata':{'orderId':reference}})
    iid=data.get('paymentIntentId')
    try:
        expiry=datetime.fromisoformat(str(data.get('expiresAt','')).replace('Z','+00:00'))
        if expiry.tzinfo is None or expiry<=datetime.now(timezone.utc):raise ValueError()
    except (ValueError,TypeError):raise HTTPException(502,'Expiration du paiement invalide') from None
    operators={}
    for op in data.get('availableOperators') or []:
        if not isinstance(op,dict):continue
        code=op.get('code');flow=op.get('flow')
        if code not in DIRECT_NAMES or op.get('countryCode')!='BF' or flow not in ('ONE_STEP','TWO_STEP','PUSH'):continue
        try:
            n=[Decimal(str(op[k])) for k in ('amount','fees','totalAmount','minAmount','maxAmount')]
            if not all(v.is_finite() and v>=0 and v==v.to_integral_value() for v in n):continue
        except (KeyError,ValueError,InvalidOperation):continue
        a,fee,total,minimum,maximum=map(int,n)
        if a!=amount or total!=a+fee or not minimum<=a<=maximum:continue
        flow='PUSH' if code=='MOOV' and op.get('requiresOtp') is False else flow
        item={'code':code,'name':DIRECT_NAMES[code],'flow':flow,'amount':a,'fees':fee,'totalAmount':total}
        import re
        if isinstance(op.get('ussdCode'),str) and re.fullmatch(r'\*[0-9*]+#',op['ussdCode']) and len(op['ussdCode'])<=64:item['ussdCode']=op['ussdCode']
        operators[code]=item
    if not isinstance(iid,str) or not iid or len(iid)>200 or not operators:raise HTTPException(502,'Aucun opérateur direct disponible')
    return {'intentId':iid,'expiresAt':expiry.isoformat(),'operators':list(operators.values()),'phase':'READY'}

def direct_send(action, intent, operator, phone, otp=''):
    if action not in ('send-otp','pay') or operator not in DIRECT_NAMES:raise HTTPException(422,'Opération invalide')
    body={'paymentIntentId':intent,'operatorCode':operator,'countryCode':'BF','customerMSISDN':phone}
    if action=='pay' and otp:body['otp']=otp
    return api('POST','/projects/{project}/direct-payment/'+action,body)

def direct_verified_paid(data,order):
    d=order.get('direct') or {}
    op=next((x for x in d.get('operators',[]) if x['code']==d.get('operatorCode')),None)
    if d.get('phase')!='PAY_SUBMITTED' or not op:return False
    if data.get('transactionStatus')!='DONE':return False
    if (str(data.get('id') or data.get('paymentIntentId') or '')!=order['intentId'] or data.get('currency')!='XOF' or data.get('selectedOperator')!=op['code'] or data.get('selectedCountryCode') not in (None,'BF') or data.get('reference') not in (None,'',order['id']) or data.get('paymentAmount')!=order['amount'] or data.get('selectedGrossAmount')!=op['totalAmount'] or data.get('paymentGrossAmount')!=op['totalAmount']):
        raise HTTPException(409,'Paiement reçu : rapprochement manuel nécessaire')
    net=data.get('selectedNetAmount')
    if not isinstance(net,(int,float)) or not 0<=net<=op['totalAmount']:raise HTTPException(409,'Montant net à vérifier')
    return True

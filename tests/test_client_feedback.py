from concurrent.futures import ThreadPoolExecutor
from test_transport import client,m,setup,post,ticket
from test_passenger import register,booking,payment
from test_management import employee

def baggage(h,stage,code='BAG-TEST',receipt='BAG-TEST'):
    return client.post('/api/v2/baggage/check/'+stage,headers=h,json={'code':code,'receiptCode':receipt})

def test_baggage_checkpoints_and_roles(setup):
    h,cid,_=setup
    row={'id':'bag-check','code':'BAG-TEST','baggageType':'unaccompanied','origin':'Ouaga','destination':'Bobo','status':'Chargé','tripId':'trip','count':1,'paid':500}
    r=client.post('/api/v2/sync',headers=h,json={'deviceId':'test','entities':{'ticket_baggage':[row]}})
    assert r.status_code==200 and not r.json()['conflicts'],r.text
    guard,guard_id=employee(cid,'gate_guard')
    with m.SessionLocal() as db:
        u=db.get(m.AppUser,guard_id);u.agency='Bobo';db.commit()
    assert baggage(guard,'arrival').status_code==403
    assert baggage(guard,'gate').status_code==409
    assert baggage(h,'arrival').json()['status']=='En magasin'
    assert baggage(h,'warehouse',receipt='OTHER').status_code==422
    assert baggage(guard,'warehouse').status_code==403
    assert baggage(guard,'gate').status_code==409
    assert baggage(h,'warehouse').json()['status']=='Sorti du magasin'
    assert baggage(guard,'gate').json()['status']=='Sorti de la gare'
    assert baggage(guard,'gate').status_code==409
    data=client.post('/api/v2/sync',headers=h,json={'deviceId':'test','entities':{}}).json()['entities']['ticket_baggage'][0]
    assert data['gateExitedBy']==guard_id
    forged=client.post('/api/v2/sync',headers=h,json={'deviceId':'test','entities':{'ticket_baggage':[{**data,'status':'Chargé'}]}}).json()
    assert any(x['type']=='baggage_checkpoint_required' for x in forged['conflicts'])

def test_wallet_disabled_until_sandbox_enabled(setup,payment):
    h=register()
    assert client.get('/api/v2/passenger/wallet',headers=h).status_code==503

def test_wallet_credit_and_booking_atomic(setup,payment,monkeypatch):
    h=register();other=register('other@example.com')
    monkeypatch.setenv('YAMPASS_ENABLE','1')
    monkeypatch.setenv('YENGAPAY_BASE_URL','https://api.sandbox.yengapay.com/api/v1')
    with m.SessionLocal() as db:
        c=db.get(m.Company,setup[1]);c.settings={**c.settings,'features':{**c.settings.get('features',{}),'yamPass':True}};db.commit()
    path='/api/v2/passenger/wallet'
    req={'id':'recharge-test-00001','amount':5000}
    assert client.post(path+'/topups',headers=h,json=req).status_code==200
    ident='wallet-'+req['id']
    assert client.post(path+'/topups/'+ident+'/verify',headers=other).status_code==404
    for _ in range(2):
        r=client.post(path+'/topups/'+ident+'/verify',headers=h)
        assert r.status_code==200,r.text
        assert r.json()['balance']==5000
    body={**booking('wallet-order-00001'),'password':'Strong-pass-123'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies=list(pool.map(lambda _:client.post(path+'/book',headers=h,json=body),range(2)))
    assert all(r.status_code==200 for r in replies),[r.text for r in replies]
    assert replies[0].json()['ticket']['id']==replies[1].json()['ticket']['id']
    assert client.get(path,headers=h).json()['balance']==0
    assert len(client.get(path,headers=h).json()['entries'])==2
    assert client.get(path,headers=other).json()['entries']==[]
    assert post(setup[0],'/tickets/confirm',{'ticket':ticket('fake',seat='A2',fare=7000,paid=7000,paymentMethod='YAM PASS')}).status_code==403

def test_courier_manifest_requires_individual_receipt(setup):
    h,cid,_=setup
    with m.SessionLocal() as db:
        row=db.get(m.EntityV3,{'company_id':cid,'entity_type':'shipments','entity_id':'courier'})
        row.payload={**row.payload,'status':'Expédié','manifestId':'manifest-check'}
        db.add(m.EntityV3(company_id=cid,entity_type='manifests',entity_id='manifest-check',payload={'id':'manifest-check','code':'M-CHECK','origin':'Ouaga','destination':'Bobo','shipmentIds':['courier'],'dispatchedAt':m.utcnow().isoformat()},version=1,updated_at=m.utcnow(),deleted=False))
        db.commit()
    base='/api/v2/courier/manifests/manifest-check'
    assert client.post(base+'/close-receipt',headers=h).status_code==409
    assert client.post(base+'/receive',headers=h,json={'code':'ABSENT'}).status_code==404
    assert client.post(base+'/receive',headers=h,json={'code':'OUA-001'}).json()['status']=='Arrivé à destination'
    assert client.post(base+'/close-receipt',headers=h).json()['arrivedAt']


def test_manual_ticket_no_second_payment(setup):
    h,cid,_=setup
    body={'reference':'PAPER-0123','tripId':'trip','seat':'A1','boardingPoint':'Ouaga','dropPoint':'Bobo','passengerName':'Voyageur','phone':'+22670000001','reason':'Souche contrôlée','proofConfirmed':True}
    a=post(h,'/manual-ticket',body)
    assert a.status_code==200,a.text
    t=a.json()['ticket']
    assert t['paid']==0 and t['balance']==0 and t['manualPaid']==5000
    assert post(h,'/manual-ticket',body).json()['ticket']['id']==t['id']
    assert post(h,'/manual-ticket',{**body,'seat':'A2'}).status_code==409
    report=client.get('/api/v2/management/cashdesk',headers=h,params={'day':t['createdAt'][:10],'agentId':t['createdBy'],'agency':t['agency']})
    assert report.status_code==200,report.text
    assert report.json()['expectedCash']==0

def test_virtual_card_and_counter_pin(setup,payment,monkeypatch):
    h=register()
    monkeypatch.setenv('YAMPASS_ENABLE','1')
    monkeypatch.setenv('YENGAPAY_BASE_URL','https://api.sandbox.yengapay.com/api/v1')
    with m.SessionLocal() as db:
        c=db.get(m.Company,setup[1]);c.settings={**c.settings,'features':{**c.settings.get('features',{}),'yamPass':True}};db.commit()
    base='/api/v2/passenger/wallet/card'
    r=client.post(base,headers=h,json={'password':'Strong-pass-123','pin':'123456'})
    assert r.status_code==200,r.text
    assert 'pinHash' not in r.text and 'pinSalt' not in r.text
    pair=client.post(base+'/pair',headers=h).json()['card']['pairingCode']
    counter='/api/v2/passenger-admin/wallet'
    admin=setup[0]
    assert client.post(counter+'/link',headers=admin,json={'pairingCode':pair,'tag':'ABC12345'}).status_code==200
    assert client.post(counter+'/lookup',headers=admin,json={'cardCode':'ABC12345','pin':'123457'}).status_code==403
    top={'cardCode':'ABC12345','pin':'123456','id':'counter-test-00001','amount':5000,'paymentMethod':'Espèces','reference':'REC-001'}
    for _ in range(2):
        r=client.post(counter+'/topup',headers=admin,json=top)
        assert r.status_code==200,r.text
        assert r.json()['balance']==5000
    r=client.post(counter+'/book',headers=admin,json={**booking('counter-order-00001'),'cardCode':'ABC12345','pin':'123456'})
    assert r.status_code==200,r.text
    assert client.get('/api/v2/passenger/wallet',headers=h).json()['balance']==0
    assert client.post(base+'/block',headers=h).status_code==200
    assert client.post(counter+'/lookup',headers=admin,json={'cardCode':'ABC12345','pin':'123456'}).status_code in (403,404,409)

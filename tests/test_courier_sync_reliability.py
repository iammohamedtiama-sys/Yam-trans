from datetime import datetime, timezone
from test_transport import client, setup

def test_distinct_courier_operations_not_false_duplicates(setup):
    h, _, _ = setup
    base = dict(origin='Ouaga', destination='Bobo', fee=2500, createdAt=datetime.now(timezone.utc).isoformat(), senderName='Test', receiverName='Test')
    rows = [{**base, 'id': ident, 'clientOperationId': ident, 'code': code} for ident, code in [('new-a','SYNC-A'),('new-b','SYNC-B')]]
    res=client.post('/api/v2/sync', headers=h, json={'deviceId':'sync-device','syncProtocol':2,'entities':{'shipments':rows}})
    assert res.status_code==200,res.text
    assert not res.json()['conflicts'],res.text
    assert {'new-a','new-b'} <= {p['id'] for p in res.json()['entities']['shipments']}
    # A retry cannot create a second row.
    again=client.post('/api/v2/sync', headers=h, json={'deviceId':'sync-device','syncProtocol':2,'entities':{'shipments':rows}})
    assert again.status_code==200
    assert sum(p['id']=='new-a' for p in again.json()['entities']['shipments'])==1

def test_colliding_code_does_not_block_independent_shipment(setup):
    h, _, _ = setup
    base = dict(origin='Ouaga',destination='Bobo',fee=2100,createdAt=datetime.now(timezone.utc).isoformat())
    rows=[{**base,'id':'collision','clientOperationId':'collision','code':'OUA-001'},{**base,'id':'valid','clientOperationId':'valid','code':'NEW-001'}]
    res=client.post('/api/v2/sync',headers=h,json={'deviceId':'sync-device','syncProtocol':2,'entities':{'shipments':rows}})
    assert res.status_code==200,res.text
    data=res.json()
    assert any(p['id']=='collision' and p['type']=='duplicate_shipment_code' for p in data['conflicts'])
    assert 'valid' in {p['id'] for p in data['entities']['shipments']}
    assert 'collision' not in {p['id'] for p in data['entities']['shipments']}

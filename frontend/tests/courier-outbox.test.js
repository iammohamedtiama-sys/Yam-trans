import test from 'node:test';
import assert from 'node:assert/strict';
import {restorePending,acceptedShipment,pendingCount,syncText,compactShipments} from '../src/courier-outbox.js';
test('recover pending own shipments after cache loss without crossing user boundaries',()=>{
 const rows=[{id:'a',status:'pending',shipment:{id:'a',createdBy:'agent'}},{id:'b',status:'pending',shipment:{id:'b',createdBy:'other'}},{id:'c',status:'review',shipment:{id:'c',createdBy:'agent'}}];
 assert.deepEqual(restorePending([],rows,'agent').map(x=>x.id),['a']);
 assert.equal(restorePending([{id:'a',_serverVersion:2}],rows,'agent')[0]._serverVersion,2)
});
test('confirmation requires actual version and no rejection',()=>{
 assert.equal(acceptedShipment('a',[{id:'a',_serverVersion:1}],[],[]),true);
 assert.equal(acceptedShipment('a',[],[],[]),false);
 assert.equal(acceptedShipment('a',[{id:'a',_serverVersion:1}],[{id:'a',entityType:'shipments'}],[]),false);
 assert.equal(acceptedShipment('a',[{id:'a',_serverVersion:1}],[],['a']),false)
});
test('session failure is not shown as server unavailable or synchronized',()=>{
 assert.match(syncText({status:'auth-error',online:true,reachable:true,pending:2}),/Session.*2 envoi/);
 assert.match(syncText({status:'online',online:true,reachable:true}),/à confirmer/);
 assert.match(syncText({status:'synced',online:true,reachable:true,pending:1}),/à transmettre/);
});
test('unacknowledged photos retained; synchronized cache compacted',()=>{
 const rows=compactShipments([{id:'a',photo:'data:1'},{id:'b',photo:'data:2',_serverVersion:1}]);
 assert.equal(rows[0].photo,'data:1');assert.equal(rows[1].photo,'');
 assert.equal(pendingCount([{createdBy:'x'},{createdBy:'x',_serverVersion:1},{createdBy:'y'}],'x'),1)
});

// Durable courier outbox, partitioned by company; server acknowledgement is required.
let dbPromise;
function openDb(){
 if(!dbPromise)dbPromise=new Promise((resolve,reject)=>{
  const req=indexedDB.open('yamtrans-courier-outbox',1);
  req.onupgradeneeded=()=>{const store=req.result.createObjectStore('records',{keyPath:['tenant','id']});store.createIndex('tenant','tenant')};
  req.onsuccess=()=>{req.result.onversionchange=()=>{req.result.close();dbPromise=null};resolve(req.result)};
  req.onerror=()=>reject(req.error);req.onblocked=()=>reject(new Error('Stockage local bloqué'));
 }).catch(e=>{dbPromise=null;throw e});
 return dbPromise;
}
async function transaction(mode,work){
 const db=await openDb();
 return new Promise((resolve,reject)=>{
  let result;const tx=db.transaction('records',mode);
  tx.oncomplete=()=>resolve(result);tx.onerror=()=>reject(tx.error||new Error('Sauvegarde locale impossible'));tx.onabort=()=>reject(tx.error||new Error('Sauvegarde locale annulée'));
  try{const req=work(tx.objectStore('records'));if(req)req.onsuccess=()=>{result=req.result}}catch(e){tx.abort();reject(e)}
 });
}
export function writeShipment(tenant,shipment){
 if(!tenant||!shipment?.id)throw new Error('Envoi sans identifiant');
 return transaction('readwrite',s=>s.put({tenant,id:shipment.id,shipment,status:'pending'}));
}
export function readOutbox(tenant){return transaction('readonly',s=>s.index('tenant').getAll(tenant))}
export function clearShipment(tenant,id){return transaction('readwrite',s=>s.delete([tenant,id]))}
export function keepForReview(tenant,shipment,entry){return transaction('readwrite',s=>s.put({tenant,id:shipment.id,shipment,status:'review',entry}))}
export function restorePending(current=[],records=[],actorId=''){
 const map=new Map(current.map(s=>[s.id,s]));
 for(const r of records){
  if(r.shipment.createdBy!==actorId)continue;
  const local=map.get(r.id);
  if(r.status==='review'){if(local&&!local._serverVersion&&String(local.updatedAt||'')<=String(r.shipment.updatedAt||''))map.delete(r.id);continue}
  if(r.status!=='pending')continue;
  if(!local||(!local._serverVersion&&String(r.shipment.updatedAt||'')>String(local.updatedAt||'')))map.set(r.id,r.shipment)
 }
 return [...map.values()]
}
export function acceptedShipment(id,remote=[],conflicts=[],rejected=[]){
 return !rejected.includes(id)&&!conflicts.some(c=>c.id===id&&(!c.entityType||c.entityType==='shipments'))&&remote.some(s=>s.id===id&&Number(s._serverVersion)>0)
}
export function pendingCount(shipments=[],actorId=''){return shipments.filter(s=>s.createdBy===actorId&&!Number(s._serverVersion)).length}
export function syncText({status,online,reachable,pending=0,review=0}){
 const suffix=pending?' · '+pending+' envoi(s) à transmettre':'';
 if(status==='auth-error')return 'Session expirée ou refusée · reconnectez-vous'+suffix;
 if(status==='storage-error')return 'Sauvegarde locale impossible · contrôle nécessaire'+suffix;
 if(!online)return 'Hors connexion'+suffix;
 if(status==='syncing')return 'Synchronisation en cours…'+suffix;
 if(status==='error')return 'Synchronisation échouée · réessayer'+suffix;
 if(!reachable)return 'Internet disponible · serveur non joignable'+suffix;
 if(pending)return 'En ligne'+suffix;
 if(review)return 'En ligne · '+review+' saisie(s) à vérifier';
 return status==='synced'?'En ligne · synchronisé':'Serveur joignable · synchronisation à confirmer';
}
export const compactShipments=rows=>rows.map(s=>s._serverVersion&&s.photo?{...s,photo:''}:s);

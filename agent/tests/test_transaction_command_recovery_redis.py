"""Legacy->Java recovery compatibility. Real Redis claim tests now live in Java
TransactionCommandStoreRedisIT and run against two independent Redis clients.
"""
import importlib.util
import json
from pathlib import Path
import pytest
from app.domains.ecommerce.transactions import TransactionProposal

path=Path(__file__).resolve().parents[2]/'scripts/migrations/import_java_confirmation.py'
spec=importlib.util.spec_from_file_location('confirmation_migration',path)
migration=importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


def legacy():
    proposal=TransactionProposal(confirmationId='cfm-original12345',action='create_order',ownerUserId='u1',
        sessionId='engine1',taskId='t1',taskRevision=0,candidateScopeId='scope1',credentialFingerprint='fp',
        payload={'itemType':'PRODUCT','itemId':42,'quantity':1,'expectedUnitPriceMinor':199,'expectedPayableMinor':199},
        preview={'itemId':42,'title':'商品','unitPriceMinor':199,'payableMinor':199},idempotencyKey='same-original-key',commandDigest='',
        createdAt='2026-11-15T00:00:00Z',expiresAt='2026-11-15T00:10:00Z',confirmedAt='2026-11-15T00:01:00Z',executionExpiresAt='2026-11-16T00:01:00Z')
    signed=proposal.model_dump(by_alias=True,mode='json',exclude={'command_digest','confirmed_at','execution_expires_at'})
    proposal.command_digest=migration.sha(json.dumps(signed,ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False))
    state={'engine':'engine1','checkout':{'taskId':'t1','revision':0,'scopeId':'scope1','pending':True,'outcome':None,
           'proposal':{'confirmationId':proposal.confirmation_id,'action':proposal.action,'preview':proposal.preview,'expiresAt':'2026-11-15T00:10:00Z'}}}
    return state,proposal


def test_pending_legacy_command_retains_key_parameters_and_becomes_readonly_recovery():
    state,p=legacy();converted=migration.convert('u1',state,p.model_dump_json(by_alias=True))
    assert converted['state']=='unknown'
    assert converted['idempotencyKey']==p.idempotency_key and converted['payload']==p.payload
    assert converted['scope']==migration.sha('u1\nbrowser-workspace')
    assert converted['digest']==migration.sha(migration.compact({k:v for k,v in converted.items() if k not in {'digest','state','outcome'}}))


@pytest.mark.parametrize('tamper',['owner','digest','missing'])
def test_migration_never_discards_uncertain_or_tampered_command(tamper):
    state,p=legacy()
    if tamper=='owner':p.owner_user_id='someone-else'
    if tamper=='digest':p.payload['quantity']=9
    raw=None if tamper=='missing' else p.model_dump_json(by_alias=True)
    with pytest.raises(AssertionError):migration.convert('u1',state,raw)


def test_terminal_receipt_survives_removed_old_proposal():
    state,p=legacy();state['checkout']['pending']=False;state['checkout']['outcome']={'action':'create_order','confirmationId':p.confirmation_id,'result':{'id':'original-order'}}
    converted=migration.convert('u1',state,None)
    assert converted['state']=='succeeded' and converted['outcome']['result']['id']=='original-order'
    assert converted['payload']=={}

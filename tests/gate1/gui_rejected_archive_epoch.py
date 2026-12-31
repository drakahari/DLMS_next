"""Actual disposable native restore and fresh reset retain old epoch archives."""
from __future__ import annotations
import argparse
import base64
import json
import time
from pathlib import Path
from unittest.mock import patch
from desktop.requests import PendingRequests
from desktop.profile_state import read_manifest, atomic_json
from desktop.recovery import RecoveryFailure
from tests.gate1.qt_checks import QtChecks
from tests.gate1.gui_study_edit import setup, facts


def request_for(store, kind):
    identifier="epoch-archive-synthetic-"+kind
    field="editId" if kind=="study_question_edit" else "request_id"
    return {"kind":kind,"payload":{field:identifier},"context":store.context()},identifier


def store_for(q):
    return PendingRequests(q.paths,q.paths["root"].name,object(),__import__("threading").RLock())


def paths_for(store):
    for kind in ("study_question_edit","review_save"):
        envelope,identifier=request_for(store,kind)
        yield kind,envelope,identifier,store._archive_path(kind,identifier)


def wait_transition(q, predicate, timeout=90):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        if predicate():return
        q.delay(.1)
    raise TimeoutError("Disposable profile transition did not settle")


def main():
    p=argparse.ArgumentParser();p.add_argument("--profile",required=True)
    p.add_argument("--phase",choices=("seed","restore","fresh","reopen"),required=True);args=p.parse_args()
    q=QtChecks(args.profile,automated=True);receipt={"passed":False,"phase":args.phase}
    evidence=q.paths["root"]/"archive-epoch-proof.json"
    backup=q.paths["downloads"]/"synthetic-epoch-backup.zip"
    try:
        if args.phase=="seed":
            setup(q); q.go("/")
            q.js("""(async()=>{const r=await fetch('/settings/backup/create',{method:'POST'});
                if(!r.ok){window.__backupError=r.status;return}
                const a=new Uint8Array(await r.arrayBuffer());let s='';for(const b of a)s+=String.fromCharCode(b);
                window.__backupBytes=btoa(s)})();true""")
            q.wait("typeof window.__backupBytes==='string'",25)
            backup.write_bytes(base64.b64decode(q.js("window.__backupBytes")))
            store=store_for(q); manifest=read_manifest(q.paths,args.profile)
            archive_paths={}
            for kind,envelope,identifier,scoped in paths_for(store):
                # Model original flat-format archives; retain exact bytes.
                legacy=scoped.parent.parent/scoped.name
                legacy.parent.mkdir(exist_ok=True)
                atomic_json(legacy,store._record(kind,envelope["payload"],identifier,envelope["context"]))
                assert store._archived(kind,envelope,identifier)
                assert store._archive_capacity(scoped)==1
                with patch("desktop.requests.MAX_RECORDS",1):
                    # Current epoch alone is bounded; no attempt to delete old evidence.
                    try:
                        store._move_archive(legacy,scoped)
                        raise AssertionError("Archive cap bypassed")
                    except RecoveryFailure as exc:
                        assert exc.status==507
                archive_paths[str(legacy)]=legacy.read_bytes().hex()
            evidence.write_text(json.dumps({"original":manifest,"archives":archive_paths}))
            receipt.update(passed=True,legacy_preserved=True,current_epoch_cap=True)
        elif args.phase=="restore":
            prior=json.loads(evidence.read_text());old=prior["original"]
            assert q.window.adopt_backup(backup)
            wait_transition(q,lambda: not q.window.import_in_progress and q.window.backend is not None
                            and q.window.backend.poll() is None and read_manifest(q.paths,args.profile)["epoch"]!=old["epoch"])
            q.wait("document.readyState==='complete' && location.pathname==='/'",30)
            updated=read_manifest(q.paths,args.profile)
            assert updated["uuid"]==old["uuid"] and updated["epoch"]!=old["epoch"]
            assert all(Path(path).read_bytes().hex()==value for path,value in prior["archives"].items())
            store=store_for(q)
            for kind,envelope,identifier,scoped in paths_for(store):
                assert store._archive_capacity(scoped)==0 and not store._archived(kind,envelope,identifier)
                try:
                    store._parts(envelope | {"context":{"profile_uuid":old["uuid"],"epoch":old["epoch"]}})
                    raise AssertionError("Old epoch was relinked")
                except RecoveryFailure as exc:
                    assert exc.code=="stale_dataset"
                # New epoch can archive the same synthetic ID separately.
                temp=q.paths["root"]/(kind+"-synthetic-record.json")
                atomic_json(temp,store._record(kind,envelope["payload"],identifier,envelope["context"]))
                with patch("desktop.requests.MAX_RECORDS",1):store._move_archive(temp,scoped)
                prior["archives"][str(scoped)]=scoped.read_bytes().hex()
            prior["restored"]=updated;evidence.write_text(json.dumps(prior))
            receipt.update(passed=True,restored_new_epoch_capacity=True,old_archives_unchanged=True)
        elif args.phase=="fresh":
            prior=json.loads(evidence.read_text())
            assert q.window.begin_maintenance("fresh",confirmed=True)
            wait_transition(q,lambda:q.window.maintenance_worker is None)
            receipt["passed"]=True
        else:
            prior=json.loads(evidence.read_text());new=read_manifest(q.paths,args.profile)
            assert new["uuid"]==prior["original"]["uuid"] and new["epoch"] not in {
                prior["original"]["epoch"],prior["restored"]["epoch"]}
            assert all(Path(path).read_bytes().hex()==value for path,value in prior["archives"].items())
            assert facts(q)["questions"]==[]
            store=store_for(q)
            for kind,envelope,identifier,scoped in paths_for(store):
                assert store._archive_capacity(scoped)==0 and not store._archived(kind,envelope,identifier)
                try:
                    store._parts(envelope | {"context":{"profile_uuid":"another-profile","epoch":new["epoch"]}})
                    raise AssertionError("Foreign profile was relinked")
                except RecoveryFailure as exc:
                    assert exc.code=="stale_dataset"
            receipt.update(passed=True,fresh_epoch_capacity=True,archives_unchanged=True,foreign_refused=True)
    finally:
        (q.paths["root"]/("archive-epoch-"+args.phase+".json")).write_text(json.dumps(receipt))
        q.close()
    print(json.dumps(receipt),flush=True)

if __name__=="__main__":main()

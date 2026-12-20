"""Create synthetic v0.7 state with the old code. Run the actual preview/apply/rollback CLI."""
from pathlib import Path
import argparse
import contextlib
import os
import json
import sqlite3
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parents[1]
SEED = """
from pathlib import Path
import sys
from openfish import store
root=store.initialize(Path(sys.argv[1]))
with store.connect(root) as db:
    for i in range(55):
        for role in ('user','assistant'):
            db.execute('INSERT INTO turns(owner,role,body,thread) VALUES(?,?,?,?)',
             ('personal',role,role+' original-'+str(i),f'{i:032x}'))
    for i in range(140):
        db.execute('INSERT INTO agent_task(id,owner,prompt,kind,status,thread,created,deadline,policy,reply) VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (str(i),'personal','task '+str(i),'chat','completed',f'{i%55:032x}',100+i,500+i,'{}','final result'))
        db.execute('INSERT INTO task_attempt(task,seq,name,signature,status,outcome) VALUES(?,?,?,?,?,?)',
                    (str(i),1,'file_read','fixture','ok','raw record'))
    for doc in store.PERSONA:
        for i in range(2):
            store.write_persona(db,'personal',doc,'private fixture '+doc+' v'+str(i),source='legacy-input')
    mid=store.remember(db,'personal','core','manual','sticky note')
    store.revise(db,'personal',mid,1,'corrected note')
"""

def contents(state):
    with contextlib.closing(sqlite3.connect(state/"openfish.sqlite")) as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0]=="ok"
        return {t:db.execute("SELECT * FROM "+t+" ORDER BY rowid").fetchall() for t in (
          "turns","memories","versions","persona","persona_versions","agent_task","task_attempt","identities","bindings")}


def probe(before):
    env={k:v for k,v in os.environ.items() if not k.startswith("OPENFISH_")}
    env.update(OPENFISH_MODE="companion",PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory() as tmp:
        state=Path(tmp)
        subprocess.run([sys.executable,"-c",SEED,tmp],cwd=before,env=env,check=True)
        initial=contents(state)
        def cli(*options):
            return subprocess.run([sys.executable,"-m","openfish.continuity_migrate",tmp,*options],
                cwd=HERE,env=env,check=True,capture_output=True,text=True).stdout
        assert "Upgrade pending True" in cli()
        assert contents(state)==initial
        cli("--apply")
        cli("--apply")
        assert contents(state)==initial
        assert "Upgrade pending False" in cli()
        with contextlib.closing(sqlite3.connect(state/"openfish.sqlite")) as db:
            assert db.execute("SELECT count(*) FROM experience WHERE turn_id IS NOT NULL").fetchone()[0]==110
            assert db.execute("SELECT count(*) FROM experience WHERE kind='legacy_attempt'").fetchone()[0]==140
            assert db.execute("SELECT count(*) FROM experience WHERE kind='legacy_trace'").fetchone()[0]==140
            assert db.execute("SELECT count(*) FROM experience WHERE at IS NULL AND turn_id IS NOT NULL").fetchone()[0]==110
            for index in ("xp_fts","note_fts"):
                if db.execute("SELECT 1 FROM sqlite_master WHERE name=?",(index,)).fetchone():
                    db.execute(f"INSERT INTO {index}({index},rank) VALUES('integrity-check',1)")
        backups=list((state/"continuity-snapshots").glob("*.sqlite"))
        assert len(backups)==1
        cli("--rollback",backups[0].name)
        assert contents(state)==initial
        assert "Upgrade pending True" in cli()
        print(json.dumps({k:len(v) for k,v in initial.items()}))
        print("PREVIEW / APPLY TWICE / COMPARE / FTS / ROLLBACK PASSED")

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--before",type=Path,required=True)
    probe(parser.parse_args().before.resolve())

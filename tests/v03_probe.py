"""Run against the unmodified v0.3 app; no network or secrets used."""
import asyncio, inspect, json, sqlite3, tempfile, time
from pathlib import Path
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openfish import provider, store, app, jobs

def main():
 with tempfile.TemporaryDirectory() as tmp:
  root=Path(tmp)
  c=TestClient(app.create_app(root))
  admin={"Authorization":"Bearer "+(root/"admin.key").read_text()}
  chat={"Authorization":"Bearer "+(root/"chat.key").read_text()}
  cfg=c.get("/api/admin",headers=admin).json()["settings"]
  cfg["tools"]=["memory_add"]
  c.put("/api/admin/settings",headers=admin,json=cfg).raise_for_status()
  report={}
  with store.connect(root) as db: db.execute("INSERT OR REPLACE INTO settings VALUES('billing_frozen','true')")
  report["unfreeze_endpoint"]=c.post("/api/admin/unfreeze",headers=admin).status_code
  with store.connect(root) as db: db.execute("DELETE FROM settings WHERE k='billing_frozen'")
  report["timezone_config"]=c.put("/api/admin/settings",headers=admin,json=cfg|{"timezone":"Asia/Shanghai"}).status_code
  result=c.post("/api/chat",headers=chat,json={"text":'/tool memory_add {"text":"tea"}'}).json()
  report["proposal_and_history"]=["proposal" in result,len(c.get("/api/history",headers=chat).json())]
  call={"id":"a","type":"function","function":{"name":"tea","arguments":"{}"}}
  try:provider.check_message({"tool_calls":[call,call|{"id":"b"}]},[{"function":{"name":"tea"}}])
  except HTTPException as e:report["multi"]=e.status_code
  reg=provider.profiles()
  reg["mock"].input_limit=64
  report["oversize_vision"]=asyncio.run(provider.completion(root,reg,"vision",[{"role":"user","content":[{"type":"text","text":"a"*1000}]}]))["content"]
  with store.connect(root) as db:store.remember(db,"personal","semantic","paper","hello")
  name=store.backup(root)
  with sqlite3.connect(root/"backups"/name) as db:
   db.executescript("ALTER TABLE memories RENAME TO original; CREATE TABLE memories AS SELECT id,owner,kind,body,source,deleted,version FROM original")
  store.restore(root,name)
  with store.connect(root) as db:report["reordered_restore_body"]=db.execute("SELECT body FROM memories").fetchone()[0]
  async def lock_probe():
   with store.connect(root) as writer:
    writer.execute("BEGIN IMMEDIATE")
    import threading
    def competing():
     with sqlite3.connect(root/"openfish.sqlite",timeout=.12) as other:
      other.execute("UPDATE settings SET v=v")
    t=time.perf_counter()
    try:competing()
    except sqlite3.OperationalError:pass
    return round((time.perf_counter()-t)*1000,1)
  report["sync_sqlite_writer_wait_ms"]=asyncio.run(lock_probe())
  async def overload():
   out=[]
   async def send(m):out.append(m)
   await app.Limits(None,0)({"type":"http"},None,send)
   return str(out[0])
  report["overload"]=asyncio.run(overload())
  report["runtime_keys"]=list(c.get("/api/admin",headers=admin).json()["runtime"])
  report["raw_usage_view"]='JSON.stringify(d.usage' in Path("openfish/app.js").read_text()
  print(json.dumps(report,ensure_ascii=False,indent=2))
if __name__=="__main__": main()

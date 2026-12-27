"""Run source-level checks into a fresh evidence directory; never clean owner state."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from datetime import datetime,timezone
ROOT=Path(__file__).resolve().parents[1]
p=argparse.ArgumentParser();p.add_argument("--out",type=Path,required=True);a=p.parse_args()
if a.out.exists():raise SystemExit("Evidence directory exists; choose a new path.")
a.out.mkdir(parents=True)
a.out=a.out.resolve()
env={**os.environ,"PYTHONPATH":str(ROOT/"src"),"PYTHONNOUSERSITE":"1","OPENBLAS_NUM_THREADS":"1"}
stages=[("python-tests",[sys.executable,"-m","pytest","-q",f"--junitxml={a.out/'pytest.xml'}"])]
node=shutil.which("node")
if node:
    for name in ("app.js","charts.js","blind.js"):
        stages.append((f"syntax-{name}",[node,"--check",str(ROOT/"src/audio_quality_lab/static"/name)]))
receipts=[]
for name,argv in stages:
    with (a.out/(name+".log")).open("w",encoding="utf-8") as log:
        try:
            r=subprocess.run(argv,cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=300)
            status="PASS" if r.returncode==0 else "FAIL"
            receipts.append({"stage":name,"status":status,"exit_code":r.returncode})
        except subprocess.TimeoutExpired:
            receipts.append({"stage":name,"status":"TIMEOUT"})
    print(name,receipts[-1]["status"],flush=True)
if not node:receipts.append({"stage":"javascript-syntax","status":"NOT_RUN","reason":"Node absent; Node is not an application runtime dependency."})
receipt={"schema":"nw.audio-lab.qualification/v1","created_utc":datetime.now(timezone.utc).isoformat(),"stages":receipts,
 "installed_windows_edge":"NOT_RUN","physical_listening":"NOT_RUN","vulnerability_audit":"NOT_RUN"}
(a.out/"qualification.json").write_text(json.dumps(receipt,indent=2),encoding="utf-8")
raise SystemExit(1 if any(x["status"] in ("FAIL","TIMEOUT") for x in receipts) else 0)

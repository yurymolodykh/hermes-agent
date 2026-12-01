
import subprocess
W="/home/hermes/.hermes/hermes-agent/.worktrees/t_prose_guard"
files=subprocess.run(["git","-C",W,"ls-files"],capture_output=True,text=True).stdout.split()
junk=[f for f in files if f.startswith(("scratch_",".probe_")) or f in ("PROGRESS.md","REPORT.md") or f.startswith("REPORT")]
for f in junk:
    at_base=subprocess.run(["git","-C",W,"cat-file","-e","1e66cd24ad04:"+f],capture_output=True).returncode==0
    print(("BASE   " if at_base else "CARD+  ")+f)

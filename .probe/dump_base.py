import subprocess, sys, pathlib
REPO = "/home/hermes/.hermes/hermes-agent/.worktrees/t_04ebb77d"
OUT = pathlib.Path("/home/hermes/.hermes/profiles/09-independent-reviewer/cache/scratch/rev04-base")
OUT.mkdir(parents=True, exist_ok=True)
names = subprocess.run(["git", "-C", REPO, "ls-tree", "--name-only", "22f6f724559a", "hermes_cli/web_routers/"],
                       capture_output=True, text=True).stdout.split()
n = 0
for name in names:
    if not name.endswith(".py"):
        continue
    blob = subprocess.run(["git", "-C", REPO, "show", f"22f6f724559a:{name}"], capture_output=True)
    (OUT / pathlib.Path(name).name).write_bytes(blob.stdout)
    n += 1
print("wrote", n, "files")

import hashlib
from pathlib import Path

installs = Path.home() / ".hermes" / "installs"
for p in (Path(__file__).resolve().parent.parent, Path(__file__).resolve().parent):
    pass
cands = [Path("/home/hermes/.hermes/hermes-agent"), Path("/home/hermes/.hermes/hermes-agent/.worktrees/t_7bdad883")]
for p in cands:
    k = hashlib.sha256(str(p.resolve()).encode()).hexdigest()[:16]
    entry = installs / k
    facts = entry / "facts.json"
    print(p, "->", k, "entry_exists", entry.exists() or entry.is_symlink(),
          "symlink", entry.is_symlink(), "facts?", facts.is_file())
print("default home:", (Path.home() / ".hermes").resolve())


import logging, os
recs=[]
class H(logging.Handler):
    def emit(self, r):
        if "does not exist" in r.getMessage(): recs.append((r.name, r.getMessage()))
logging.getLogger().addHandler(H()); logging.getLogger().setLevel(logging.DEBUG)
os.environ["TERMINAL_CWD"]="/home/hermes/.hermes/shared"
from agent.skill_commands import _skill_dirs_signature
s=_skill_dirs_signature()
print("sig ok:", s is not None)
print("n warn:", len(recs), recs)

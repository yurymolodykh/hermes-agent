
import logging, os, sys
recs=[]
class H(logging.Handler):
    def emit(self, r):
        if "does not exist" in r.getMessage(): recs.append((r.name, r.getMessage()))
logging.getLogger().addHandler(H()); logging.getLogger().setLevel(logging.DEBUG)
os.environ["HERMES_HOME"]="/home/hermes/.hermes"
from agent.skill_commands import published_scopes_signature
sig = published_scopes_signature()
print("scopes:", len(sig))
print("warnings:", len(recs), recs[:3])

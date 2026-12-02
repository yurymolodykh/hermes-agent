"""Bind a worker snapshot BEFORE any runtime import, exactly like managed_worker.bind_worker_policy."""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("HERMES_HOME", "/home/hermes/.hermes/profiles/02-hermes-platform")
from agent.safe_worker_policy import _bind_worker_config
_bind_worker_config(json.loads(os.environ["SNAP"]))
import hermes_acl_scope as sc
from hermes_cli.config_effective import load_user_config_effective
from hermes_constants import get_default_hermes_root
from hermes_cli.config import get_config_path
print("config path      :", get_config_path())
print("root config      :", str(get_default_hermes_root()) + "/config.yaml")
print("snapshot-as-user :", json.dumps(load_user_config_effective().get("acl")))
print("root-as-user     :", json.dumps(load_user_config_effective(os.path.join(get_default_hermes_root(),"config.yaml")).get("acl")), "(must be {\"enabled\": true...} if root is really read)")
print("_user_layer_flag :", sc._user_layer_flag("acl","enabled"))
print("acl_enabled()    :", sc.acl_enabled())
from hermes_acl.policy import wrap_argv
a=["bash","-c","true"]
print("wrapped?         :", wrap_argv(list(a), workspace=os.getcwd()) != a)

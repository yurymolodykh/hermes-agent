import sys, os, json
sys.path.insert(0, "/home/hermes/.hermes/hermes-agent/.worktrees/t_96f623ee")
os.environ.setdefault("HERMES_HOME", "/home/hermes/.hermes/profiles/02-hermes-platform")
frozen = json.loads(sys.argv[1])
from agent.safe_worker_policy import _bind_worker_config
_bind_worker_config(frozen)
import hermes_acl_scope as sc
from hermes_acl.policy import acl_enabled
print("snapshot acl:", json.dumps(__import__('hermes_cli.config_effective', fromlist=['x']).load_user_config_effective().get('acl')))
print("_user_layer_flag:", sc._user_layer_flag("acl", "enabled"))
print("acl_enabled():", acl_enabled())

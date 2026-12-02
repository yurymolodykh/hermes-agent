import json, os, sys
mode = sys.argv[1]
if mode == "ordinary":
    from hermes_cli.config_effective import load_user_config_effective
    cfg = load_user_config_effective()
    from agent.safe_worker_policy import _bind_worker_config
    _bind_worker_config(cfg)
else:
    import copy
    from hermes_cli.config_defaults import DEFAULT_CONFIG
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    from agent.safe_worker_policy import _bind_safe_worker_policy
    _bind_safe_worker_policy(safe_mode=True, ignore_user_config=True, config=cfg)
import hermes_acl_scope as s
print(mode, "snapshot acl:", json.dumps(__import__('hermes_cli.config_effective', fromlist=['x']).load_user_config_effective().get('acl')))
print(mode, "user_layer_flag:", s._user_layer_flag("acl","enabled"))
print(mode, "acl_enabled:", s.acl_enabled())

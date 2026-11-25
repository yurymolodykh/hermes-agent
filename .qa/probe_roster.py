"""Independent re-measure of hermes_acl_profiles.allows() against the LIVE roster.

Read-only: reads /home/hermes/.hermes/acl/profile-bindings.json through the module's own
loader, no writes, no gateway contact. Prints one row per (person, profile) probe.
"""
import json
import sys

import hermes_acl_bindings as hb
import hermes_acl_profiles as acl
from gateway.owner_identity import host_owner_subject, is_host_owner
from hermes_constants import profile_name_for_home, get_default_hermes_root, named_profile_home

hb.reset_cache()
reg = hb.load_cached()
print("multi_user_enabled():", acl.multi_user_enabled())
print("default_hermes_root:", get_default_hermes_root())
print("owner_subject:", host_owner_subject())
persons = reg.persons if hasattr(reg, "persons") else None
print("registry type:", type(reg).__name__)
try:
    print("person count:", len(list(reg.personal_profiles_of("person/maria.safronova"))) and "ok")
except Exception as exc:
    print("pp error", exc)
print("maria personal_profiles:", sorted(reg.personal_profiles_of("person/maria.safronova")))
print("shared_profiles:", sorted(reg.shared_profiles()))

probes = [
    ("person/maria.safronova", "01-orchestrator"),
    ("person/maria.safronova", "01-ksenia-kozlovskaya"),
    ("person/maria.safronova", "01-maria-safronova"),
    ("person/maria.safronova", "02-hermes-platform"),
    ("person/maria.safronova", "03-software-engineer"),
    ("person/maria.safronova", "16-personal"),
    ("person/maria.safronova", "default"),
    (host_owner_subject(), "01-orchestrator"),
    (host_owner_subject(), "16-personal"),
    (host_owner_subject(), "01-maria-safronova"),
]
print("\n%-28s %-26s %-7s %s" % ("person", "profile", "allows", "gate verdict"))
for subject, name in probes:
    allowed = acl.allows(subject, name)
    print("%-28s %-26s %-7s %s" % (subject, name, allowed, "PASS" if allowed else "REFUSED"))

print("\nis_owner(maria):", acl.is_owner("person/maria.safronova"))
print("is_owner(owner):", acl.is_owner(host_owner_subject()))
print("is_host_owner('person/yury'):", is_host_owner("person/yury"))

# profile_name_for_home on real dirs
for name in ("01-orchestrator", "01-maria-safronova"):
    d = get_default_hermes_root() / "profiles" / name
    print(f"profile_name_for_home({d}) ->", profile_name_for_home(d))
print("profile_name_for_home(root) ->", profile_name_for_home(get_default_hermes_root()))
print("profile_name_for_home(profiles dir) ->",
      profile_name_for_home(get_default_hermes_root() / "profiles"))
print("profile_name_for_home(nonexistent) ->",
      profile_name_for_home(get_default_hermes_root() / "profiles" / "no-such-profile"))

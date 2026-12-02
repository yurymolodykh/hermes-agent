import sys
sys.path.insert(0, "/home/hermes/.hermes/kanban/workspaces/t_01ca29df")
from gateway.owner_delivery_policy import OwnerDeliveryConfig

c = OwnerDeliveryConfig()
print([(p, c.covers(p)) for p in ("local", "telegram", "desktop")])
print("platforms:", getattr(c, "platforms", None))

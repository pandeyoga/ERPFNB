import asyncio, sys, time
sys.path.insert(0, __file__.rsplit("/", 1)[0])
import boot
p = boot._install("audit_snapshot", True, None)
t = time.time()
for line in boot.run_seeds(log=sys.stderr):
    print(line)
boot.save_snapshot(p["sync"], "audit_snapshot")
print("snapshot", round(time.time() - t), "s", len(p["sync"]["audit_snapshot"].list_collection_names()), "collections")

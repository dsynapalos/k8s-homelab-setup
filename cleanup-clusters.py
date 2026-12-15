from playbook_runner import run

# Remove artifacts afterwards so the next run starts from .env only
run("cleanup_cluster.yaml", cleanup_after=True)

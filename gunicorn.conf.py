def post_worker_init(worker):
    # Resume interrupted imports even before the first visit after a restart.
    from app import DATA
    import repo_import
    repo_import.start(DATA)

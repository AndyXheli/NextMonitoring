from waitress import serve

from . import config, db, geo, monitor, web

db.init()
geo.load()
web.ensure_password()
web.seed_from_env()
monitor.start()
print(f"NextMonitoring listening on port {config.PORT}", flush=True)
serve(web.app, host="0.0.0.0", port=config.PORT, threads=8, ident=None)

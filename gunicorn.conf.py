# One worker, one thread: backup/restore uses a per-process MAINTENANCE flag and SQLite single-writer.
bind = "0.0.0.0:8000"
workers = 1
threads = 1
timeout = 60
accesslog = "-"

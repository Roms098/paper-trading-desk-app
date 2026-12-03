import os

bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"
accesslog = "-"
# Intentionally omit the request URI; it would contain the access-token path.
access_log_format = '%(h)s %(m)s %(s)s %(L)s'

import urllib.request

RETRIES = 3
TIMEOUT = 5
URL = "https://hooks.example.invalid/notify"


def send(msg):
    for _ in range(RETRIES):
        try:
            return urllib.request.urlopen(URL, data=msg.encode(), timeout=TIMEOUT)
        except OSError:
            continue

"""Restart the server automatically if it exits.  python -m tools.run_forever [server args]"""
import subprocess, sys, time
while True:
    code = subprocess.call([sys.executable, "-m", "server.app", *sys.argv[1:]])
    print(f"server exited ({code}); restarting in 2 s - it will come back PAUSED if a round was running")
    time.sleep(2)

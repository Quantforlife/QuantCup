"""Copy the data folder to a USB drive / standby laptop every 30 s.  python -m tools.mirror data E:\vyron_backup"""
import shutil, sys, time
src, dst = sys.argv[1], sys.argv[2]
while True:
    try:
        shutil.copytree(src, dst, dirs_exist_ok=True)
        print(time.strftime("%H:%M:%S"), "mirrored")
    except Exception as e:
        print("mirror failed:", e)
    time.sleep(30)

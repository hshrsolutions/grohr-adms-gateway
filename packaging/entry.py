import multiprocessing
import sys

from grohr_adms_gateway.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())

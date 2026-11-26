"""Start one fenced work slot with inherited limits on a dedicated dyno."""
import os
import re


def main():
    name = re.fullmatch(r"worker\.([1-9][0-9]?)", os.environ.get("DYNO", ""))
    if name is None:
        raise SystemExit("The bounded worker requires a numbered worker dyno.")
    lane = int(name[1])
    for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[name] = "1"
    from .infrastructure.process_worker import DYNO_MEMORY_MIB, prepare_process_worker

    os.environ["NEWGLASS_DYNO_MEMORY_MIB"] = str(DYNO_MEMORY_MIB)
    prepare_process_worker(lane)

    from .worker_v2 import main as serve

    serve(["--bounded-worker", str(lane)])


if __name__ == "__main__":
    main()

"""Start one fenced work slot with inherited limits on a dedicated dyno."""
import os


def main():
    dyno = os.environ.get("DYNO")
    if dyno not in {"worker.1", "worker.2"}:
        raise SystemExit("The bounded worker requires worker.1 or worker.2.")
    lane = int(dyno[-1])
    for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[name] = "1"
    from .infrastructure.process_worker import DYNO_MEMORY_MIB, prepare_process_worker

    os.environ["NEWGLASS_DYNO_MEMORY_MIB"] = str(DYNO_MEMORY_MIB)
    prepare_process_worker(lane)

    from .worker_v2 import main as serve

    serve(["--bounded-worker", str(lane)])


if __name__ == "__main__":
    main()

import argparse
from .service import ingest_directory

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ingest Cascadia JSON exports")
    parser.add_argument("--data-dir", default="./data")
    parser.add_argument("--tenant", default="cascadia-demo")
    args = parser.parse_args()
    print(ingest_directory(args.tenant, args.data_dir))

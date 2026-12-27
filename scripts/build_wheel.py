"""Build this product's wheel from source, without fetching build tools."""
import argparse
from pathlib import Path
import os
ROOT=Path(__file__).resolve().parents[1]
p=argparse.ArgumentParser();p.add_argument("--out",type=Path,required=True);args=p.parse_args()
if args.out.exists():
    raise SystemExit("Output exists; choose a new build directory.")
args.out.mkdir(parents=True)
os.chdir(ROOT)
from setuptools import build_meta
print(build_meta.build_wheel(str(args.out.resolve())))

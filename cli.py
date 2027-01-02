"""
Command-Line Interface (CLI) for Las2Web.
Provides headless single-file, merged multi-file, and separate batch COPC / Potree 2.x conversion.
"""

import argparse
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.core.converter import (
    DEFAULT_FORMAT,
    ConversionTask,
    collect_pointcloud_files,
    get_default_copc_path,
)
from src.core.logging_utils import install_excepthook, setup_logging
from src.core.server import open_in_bim_scope, stop_pointcloud_server


def main():
    setup_logging()
    install_excepthook()
    parser = argparse.ArgumentParser(
        description="Las2Web - Point Cloud to COPC (.copc.laz) / Potree 2.x Converter CLI"
    )
    parser.add_argument(
        "inputs",
        nargs="+",
        help="Path(s) to point cloud file(s) (.las/.laz) or folder(s) containing them",
    )
    parser.add_argument(
        "-f",
        "--format",
        choices=["copc", "potree", "both"],
        default=DEFAULT_FORMAT,
        help=f"Output format (default: {DEFAULT_FORMAT})",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Target output file/directory (merged mode) or parent directory (with --separate)",
    )
    parser.add_argument(
        "-m",
        "--method",
        choices=["poisson", "poisson_average", "random"],
        default="poisson",
        help="Point sampling method (default: poisson)",
    )
    parser.add_argument(
        "--encoding",
        choices=["UNCOMPRESSED", "BROTLI"],
        default="UNCOMPRESSED",
        help="Potree octree binary chunk encoding (default: UNCOMPRESSED)",
    )
    parser.add_argument(
        "--attributes",
        nargs="+",
        default=None,
        help="Subset of Potree point attributes to export (e.g. --attributes rgb intensity; position is always included)",
    )
    parser.add_argument(
        "--compress-chunks",
        action="store_true",
        help="Compress temporary intermediate chunks to reduce peak disk space usage (Potree CPU fallback)",
    )
    parser.add_argument(
        "--separate",
        action="store_true",
        help="Convert multiple input files independently instead of merging them into one octree",
    )
    parser.add_argument(
        "--engine",
        choices=["auto", "cuda", "cpu"],
        default="auto",
        help="Conversion engine selection (default: auto)",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Automatically launch local CORS/Range server and open BIM-Scope 3D viewer upon completion",
    )

    args = parser.parse_args()

    raw_paths = [Path(p) for p in args.inputs]
    for p in raw_paths:
        if not p.exists():
            print(f"Error: Input path does not exist: {p}", file=sys.stderr)
            sys.exit(1)

    files = collect_pointcloud_files(raw_paths)
    if not files:
        print("Error: No supported .las or .laz point cloud files found.", file=sys.stderr)
        sys.exit(1)

    source_root = raw_paths[0] if (len(raw_paths) == 1 and raw_paths[0].is_dir()) else None

    if args.separate and len(files) > 1:
        tasks = []
        for f in files:
            out_dir = None
            copc_out = None
            if args.output:
                base_out = Path(args.output)
                if args.format == "copc":
                    copc_out = base_out / get_default_copc_path(f).name
                elif args.format == "potree":
                    out_dir = base_out / f"{f.stem}_potree"
                else:
                    out_dir = base_out / f"{f.stem}_potree"
                    copc_out = base_out / get_default_copc_path(f).name
            tasks.append(
                ConversionTask(
                    input_file=f,
                    output_dir=out_dir,
                    copc_output_path=copc_out,
                    output_format=args.format,
                    method=args.method,
                    encoding=args.encoding,
                    attributes=args.attributes,
                    compress_chunks=args.compress_chunks,
                    engine=args.engine,
                )
            )
    else:
        tasks = [
            ConversionTask(
                input_file=files,
                output_dir=args.output,
                output_format=args.format,
                method=args.method,
                encoding=args.encoding,
                attributes=args.attributes,
                compress_chunks=args.compress_chunks,
                engine=args.engine,
                source_root=source_root,
            )
        ]

    print("=== Las2Web Point Cloud Conversion ===")
    print(f"Format:        {args.format}")
    print(f"Input files:   {len(files)} ({'separate batch' if len(tasks) > 1 else 'merged' if len(files) > 1 else files[0].name})")
    print(f"Method:        {args.method}")
    if args.format in ("potree", "both"):
        print(f"Encoding:      {args.encoding}")
        print(f"Attributes:    {', '.join(args.attributes) if args.attributes else 'all'}")
    print(f"Engine:        {args.engine}")
    print("---------------------------------------")

    last_preview_target: Path | None = None
    for idx, task in enumerate(tasks, 1):
        prefix = f"[{idx}/{len(tasks)}] " if len(tasks) > 1 else ""
        if task.output_format == "copc":
            print(f"{prefix}Output file:   {task.copc_output_path}")
        elif task.output_format == "potree":
            print(f"{prefix}Output folder: {task.output_dir}")
        else:
            print(f"{prefix}Potree folder: {task.output_dir}")
            print(f"{prefix}COPC file:     {task.copc_output_path}")

        def on_progress(percent: int, message: str):
            print(f"{prefix}[{percent:3d}%] {message}")

        def on_log(line: str):
            lower = line.lower()
            if any(k in lower for k in ("error", "fail", "warn", "[info]", "[engine]")):
                print(f"  {line}", file=sys.stderr)
            elif any(k in line for k in ("Indexed", "Chunking", "closing", "duration", "total points", "COPC done")):
                print(f"  {line}")

        result = task.run(on_progress=on_progress, on_log=on_log)
        print("---------------------------------------")
        if result["success"]:
            last_preview_target = result.get("preview_target")
            print(f"{prefix}Success! Converted in {result['elapsed_seconds']:.2f} seconds.")
            if result.get("copc_path"):
                info = result.get("copc_info") or {}
                size_mb = info.get("file_size", 0) / (1024 * 1024)
                ratio = info.get("ratio_pct")
                ratio_str = f", {ratio:.1f}% of input" if ratio is not None else ""
                print(f"{prefix}COPC output:   {result['copc_path']} ({size_mb:.2f} MiB{ratio_str})")
            if result.get("metadata_path"):
                print(f"{prefix}Potree output: {result['output_dir']}")
        else:
            print(f"{prefix}Conversion Failed: {result.get('error')}", file=sys.stderr)
            sys.exit(1)

    if args.preview and last_preview_target:
        print("Starting local CORS/Range server and launching BIM-Scope viewer...")
        url = open_in_bim_scope(last_preview_target)
        print(f"Viewer URL: {url}")
        print("Press Ctrl+C to stop local preview server.")
        try:
            import time
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\nStopping preview server...")
        finally:
            stop_pointcloud_server()
            print("Server stopped.")


if __name__ == "__main__":
    main()

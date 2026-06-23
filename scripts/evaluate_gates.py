from __future__ import annotations

import argparse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Evaluate trading gates.")
    parser.add_argument(
        "--fill-model",
        default="queue_aware",
        choices=("touch_cross", "queue_aware", "touch"),
        help="Paper fill model used for sensitivity evaluation.",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    print(f"evaluate_gates not implemented yet (fill_model={args.fill_model})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Prepare a data-owner-aware wrapper for the pinned NNoM MNIST graph."""

import argparse
from pathlib import Path
import re
import shutil


def replace_once(text, before, after):
    if text.count(before) != 1:
        raise ValueError(f"Unexpected NNoM source: {before}")
    return text.replace(before, after)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("nnom", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--align-weights", action="store_true",
                        help="Align the pinned graph's Q7 weights and biases for CMSIS word loads.")
    args = parser.parse_args()
    example = args.nnom / "examples/mnist-simple/mcu"
    args.output.mkdir(parents=True, exist_ok=True)
    weights = (example / "weights.h").read_text()
    weights = replace_once(weights, "static int8_t nnom_input_data[784];\n"
                           "static int8_t nnom_output_data[10];\n", "")
    weights = replace_once(weights, "nnom_model_create(void)\n{\n\tstatic nnom_model_t model;",
                           "nnom_model_create(nnom_model_t *model, int8_t *nnom_input_data, "
                           "int8_t *nnom_output_data)\n{")
    weights = weights.replace("model.", "model->").replace("&model", "model")
    # This sample predates the explicit dilation parameter in NNoM 0.4.1.
    for kernels in (12, 24, 48):
        call = f"Conv2D({kernels}, kernel(3, 3), stride(1, 1), "
        weights = replace_once(weights, call, call + "kernel(1, 1), ")
    weights = replace_once(weights, "model_compile(model, layer[0], layer[14]);",
                           "if (model_compile(model, layer[0], layer[14]) != NN_SUCCESS) return NULL;")
    if args.align_weights:
        weights, count = re.subn(
            r"^(static const int8_t (?:conv2d_[1-3]|dense_[12])_(?:weights|bias)\[\]) =",
            r"\1 __attribute__((aligned(4))) =", weights, flags=re.MULTILINE)
        if count != 10:
            raise ValueError("Unexpected weights or biases in the pinned model")
    (args.output / "mnist_weights.h").write_text(weights)
    shutil.copyfile(example / "image.h", args.output / "mnist_images.h")
    port = (args.nnom / "port/nnom_port.h").read_text()
    port = replace_once(port, "printf(__VA_ARGS__)", "((void)0)")
    (args.output / "nnom_port.h").write_text(port)


if __name__ == "__main__":
    main()

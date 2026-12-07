"""Common facts for the new vision and UART tests."""


REPORTS = 8
PERIOD_US = 20_000
IMAGES = (2, 9)


def target_payload(mode, sequence):
    return (0x51c4a93 ^ (mode * 0x487 + sequence * 0x107)) & 0xfffffff


def check_job(label, digest, image, gold):
    expected, predicted, fingerprint = gold[image]
    if label != predicted or digest != fingerprint or label != expected:
        raise ValueError(f"Unexpected model output for input {image}")


def load_gold(path):
    return {index: (target, prediction, digest)
            for index, target, prediction, digest in (
                map(int, line.split()) for line in path.read_text().splitlines())}

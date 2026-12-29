"""Resolve explicitly supplied local model definitions for optional live comparisons."""
from hashlib import sha256
import os
from pathlib import Path

MODELS = {
    "chimera78/spin78.pml": "0d9a177ea6ae606596afcc7e8dce9d46a61dcb81a47bf46a487868825b274ec5",
    "cross77/Orders.als": "6bd7dc6f4f3193a5a1698dd4fe15b190889f6271be2f8ded0bda2adcf7393768",
    "cross77/Orders.cs": "a8eb18e054470908718e9b163ae190751a2d10ab714d79a3177215a4b2bd3cf7",
    "cross77/Orders.csproj": "6470f237e5ae3367752ec2e5ab09c5a339918549dd6c6b7fb925e723b26b3c34",
    "cross77/Orders.pm": "e1ed81f7d10ebc6fd31bdd75f8b00e06d65a698d3536d5f3337d42c90cc902fd",
    "cross77/Orders.pml": "0fc7b0f87e1148ddcac13ae223d438921e44c1ce17dff08f5913e7b1558f12d7",
    "cross77/OrdersJPF.java": "6558fdf8c4d21911791be3ac6e1bd924d77f9342c076e2740ecf87dd05f283b0",
    "mutual75/Contract.p": "27d07eed3579134ab895f60f60efe2f93c3f9b9d7eef4f06e18f3a1608071b5c",
    "mutual75/Cross.pproj": "86981db86601b97f486f7adfc36cd89a785eef93fc0a45944195a811df9e30fb",
    "polish76/Contract76.p": "7bf4f58fce43ccb2b357ff536019eced41dd18222b1901ac9cd24aed51f49a87",
    "polish76/Contract76.tla": "8b22240562c91472d46825db41100eafcad446d7f8894582e6296191e9e30012"
}


def source(name):
    if name not in MODELS:
        raise ValueError("unexpected model")
    directory = os.environ.get("UNHARNESS_MODEL_DIR")
    if not directory or not Path(directory).is_absolute():
        raise ValueError("set UNHARNESS_MODEL_DIR to the local model input directory")
    folder = Path(directory).resolve(strict=True)
    path = (folder / name).resolve(strict=True)
    if not path.is_relative_to(folder) or sha256(path.read_bytes()).hexdigest() != MODELS[name]:
        raise ValueError("model does not match the reference")
    return path

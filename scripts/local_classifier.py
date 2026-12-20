"""Local CLIP image classification using ONNX Runtime."""

from pathlib import Path

import numpy as np
import onnxruntime as ort

from PIL import Image, ImageOps
from tokenizers import Tokenizer


CATEGORIES = {
    "People": "a photograph of people or a portrait",
    "Nature": "a scenic natural landscape with mountains forests or lakes",
    "Travel": "a tourist photograph of landmarks and sightseeing",
    "Food": "a photograph of food meals or drinks",
    "Animals": "a photograph of an animal or pet",
    "Celebrations": "a birthday celebration party or wedding",
    "Vehicles": "a photograph of a car motorcycle or vehicle",
    "Documents": "a photograph of a printed document or receipt",
    "Screenshots": "a screenshot of a computer or phone screen",
    "Buildings": "a photograph of architecture or buildings",
    "Everyday": "an ordinary photograph of everyday objects",
}


def normalize(values):
    return values / np.maximum(
        np.linalg.norm(values, axis=-1, keepdims=True),
        1e-12
    )


class LocalClassifier:

    def __init__(self, model_dir, threads=2):
        model_dir = Path(model_dir)

        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1

        self.text = ort.InferenceSession(
            str(model_dir / "text_model_quantized.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"]
        )

        self.vision = ort.InferenceSession(
            str(model_dir / "vision_model_quantized.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"]
        )

        tokenizer = Tokenizer.from_file(
            str(model_dir / "tokenizer.json")
        )

        pad_token = "<|endoftext|>"
        pad_id = tokenizer.token_to_id(pad_token)

        tokenizer.enable_truncation(max_length=77)

        tokenizer.enable_padding(
            length=77,
            pad_id=pad_id,
            pad_token=pad_token
        )

        self.labels = list(CATEGORIES)

        encoded = tokenizer.encode_batch(
            list(CATEGORIES.values())
        )

        ids = np.asarray(
            [x.ids for x in encoded],
            dtype=np.int64
        )

        mask = np.asarray(
            [x.attention_mask for x in encoded],
            dtype=np.int64
        )

        positions = np.broadcast_to(
            np.arange(ids.shape[1], dtype=np.int64),
            ids.shape
        ).copy()

        available = {
            "input_ids": ids,
            "attention_mask": mask,
            "position_ids": positions
        }

        inputs = {
            item.name: available[item.name]
            for item in self.text.get_inputs()
        }

        self.text_vectors = normalize(
            self.text.run(["text_embeds"], inputs)[0]
        )

    def classify(self, path):
        with Image.open(path) as image:
            image = ImageOps.exif_transpose(image).convert("RGB")

            image = ImageOps.fit(
                image,
                (224, 224),
                method=Image.Resampling.BICUBIC
            )

            pixels = np.asarray(
                image,
                dtype=np.float32
            ) / np.float32(255.0)

        mean = np.array(
            [0.48145466, 0.4578275, 0.40821073],
            dtype=np.float32
        )

        std = np.array(
            [0.26862954, 0.26130258, 0.27577711],
            dtype=np.float32
        )

        pixels = (pixels - mean) / std

        pixels = np.ascontiguousarray(
            pixels.transpose(2, 0, 1)[None, ...]
        )

        embedding = normalize(
            self.vision.run(
                ["image_embeds"],
                {"pixel_values": pixels}
            )[0]
        )

        scores = (embedding @ self.text_vectors.T)[0]

        order = np.argsort(scores)[::-1]

        best = int(order[0])
        second = int(order[1])

        score = float(scores[best])
        margin = score - float(scores[second])

        accepted = score >= 0.24 and margin >= 0.025

        return {
            "category": self.labels[best] if accepted else "Uncertain",
            "best_match": self.labels[best],
            "similarity": round(score, 4),
            "margin": round(margin, 4),
        }

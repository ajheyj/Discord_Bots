"""Identify stat-row icons using feature descriptors from reference screenshots."""
import json
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np


@lru_cache(maxsize=1)
def references():
    path = Path(__file__).with_name('stat_icon_features.json')
    return json.loads(path.read_text()) if path.exists() else {}


def icon_rows(image):
    gray = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY)
    detector = cv2.ORB_create(nfeatures=14000, nlevels=1, edgeThreshold=8, fastThreshold=12)
    points, descriptors = detector.detectAndCompute(gray, None)
    if descriptors is None or len(descriptors) < 2:
        return []
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
    rows = []
    for reference, ((width, height), coords, codes) in references().items():
        key = reference.split(':')[0]
        sample = np.array([list(bytes.fromhex(code)) for code in codes], dtype=np.uint8)
        matches = [(a.queryIdx, a.trainIdx) for a, b in matcher.knnMatch(sample, descriptors, k=2)
                   if a.distance < .76 * b.distance]
        if len(matches) < 8:
            continue
        src = np.float32([coords[a] for a, _ in matches])
        dst = np.float32([points[b].pt for _, b in matches])
        transform, inliers = cv2.estimateAffinePartial2D(src, dst, ransacReprojThreshold=4)
        if transform is None or int(inliers.sum()) < 8:
            continue
        corners = cv2.transform(np.float32([[[0, 0], [width, 0], [0, height], [width, height]]]), transform)[0]
        left, top = corners.min(axis=0)
        right, bottom = corners.max(axis=0)
        if 20 <= bottom-top <= image.height / 3 and 20 <= right-left <= image.width / 3:
            if not any(row[0] == key and abs(row[2]-top) < 15 for row in rows):
                rows.append((key, left, top, right, bottom))
    return rows

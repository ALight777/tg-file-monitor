"""Isolated poster candidate vision scoring (OpenCV Haar/HOG face & person detection).

Designed to run in a short-lived subprocess via ``python -m app.poster_vision <image_path>``
so ``cv2`` / ``numpy`` and Haar/HOG C-heap allocations are reclaimed immediately on exit
instead of staying resident in the Gunicorn worker.
"""

from __future__ import annotations

import json
import os
import sys
import threading

_VISION_LOCK = threading.Lock()
_FACE_DETECTOR = None
_PROFILE_FACE_DETECTOR = None
_PERSON_DETECTOR = None


def score_poster_candidate_fallback(path: str) -> dict:
    result = {
        "score": 0.0,
        "face_count": 0,
        "person_count": 0,
        "quality_score": 0.0,
        "selection_label": "画面质量较优",
    }
    file_path = str(path or "").strip()
    if not file_path or not os.path.isfile(file_path):
        return result
    try:
        from PIL import Image, ImageStat

        with Image.open(file_path) as image:
            gray = image.convert("L").resize((160, 160))
            stats = ImageStat.Stat(gray)
            contrast = float(stats.stddev[0] if stats.stddev else 0.0)
            brightness = float(stats.mean[0] if stats.mean else 0.0)
            entropy = float(gray.entropy())
        quality_score = (
            min(contrast / 64.0, 1.0) * 40.0
            + max(0.0, 1.0 - (abs(brightness - 128.0) / 128.0)) * 25.0
            + min(entropy / 8.0, 1.0) * 35.0
        )
        result.update({
            "score": round(quality_score, 3),
            "quality_score": round(quality_score, 3),
            "selection_label": "人物检测不可用，已选择画质较优画面",
        })
    except Exception:
        pass
    return result


def score_poster_candidate_opencv(path: str) -> dict:
    file_path = str(path or "").strip()
    if not file_path or not os.path.isfile(file_path):
        return {
            "score": 0.0,
            "face_count": 0,
            "person_count": 0,
            "quality_score": 0.0,
            "selection_label": "画面质量较优",
        }

    import cv2

    image = cv2.imread(file_path)
    if image is None or image.size <= 0:
        raise ValueError("OpenCV 无法读取候选图片")

    height, width = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    brightness = float(gray.mean())
    contrast = float(gray.std())
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    saturation = float(hsv[:, :, 1].mean())
    brightness_score = max(0.0, 1.0 - (abs(brightness - 128.0) / 128.0)) * 22.0
    contrast_score = min(contrast / 64.0, 1.0) * 22.0
    sharpness_score = min(sharpness / 500.0, 1.0) * 46.0
    saturation_score = min(saturation / 110.0, 1.0) * 10.0
    quality_score = brightness_score + contrast_score + sharpness_score + saturation_score
    if brightness < 22.0 or brightness > 238.0:
        quality_score -= 60.0

    global _FACE_DETECTOR, _PROFILE_FACE_DETECTOR, _PERSON_DETECTOR
    with _VISION_LOCK:
        if _FACE_DETECTOR is None:
            detector_path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
            detector = cv2.CascadeClassifier(detector_path)
            _FACE_DETECTOR = detector if not detector.empty() else False
        if _PROFILE_FACE_DETECTOR is None:
            detector_path = os.path.join(cv2.data.haarcascades, "haarcascade_profileface.xml")
            detector = cv2.CascadeClassifier(detector_path)
            _PROFILE_FACE_DETECTOR = detector if not detector.empty() else False

        min_face_side = max(24, int(min(width, height) * 0.07))
        faces = []
        if _FACE_DETECTOR:
            faces = list(_FACE_DETECTOR.detectMultiScale(
                gray,
                scaleFactor=1.1,
                minNeighbors=4,
                minSize=(min_face_side, min_face_side),
            ))
        if not faces and _PROFILE_FACE_DETECTOR:
            faces = list(_PROFILE_FACE_DETECTOR.detectMultiScale(
                gray,
                scaleFactor=1.12,
                minNeighbors=4,
                minSize=(min_face_side, min_face_side),
            ))
            if not faces:
                flipped_faces = list(_PROFILE_FACE_DETECTOR.detectMultiScale(
                    cv2.flip(gray, 1),
                    scaleFactor=1.12,
                    minNeighbors=4,
                    minSize=(min_face_side, min_face_side),
                ))
                faces = [
                    (width - int(x) - int(w), int(y), int(w), int(h))
                    for x, y, w, h in flipped_faces
                ]

        people = []
        if not faces:
            if _PERSON_DETECTOR is None:
                hog = cv2.HOGDescriptor()
                hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
                _PERSON_DETECTOR = hog
            people, _ = _PERSON_DETECTOR.detectMultiScale(
                image,
                winStride=(8, 8),
                padding=(8, 8),
                scale=1.05,
            )
            people = list(people)

    frame_area = max(1.0, float(width * height))
    face_count = len(faces)
    person_count = len(people)
    score = quality_score
    if face_count:
        largest_face = max(faces, key=lambda rect: int(rect[2]) * int(rect[3]))
        face_area_ratio = (float(largest_face[2]) * float(largest_face[3])) / frame_area
        face_center_x = float(largest_face[0]) + (float(largest_face[2]) / 2.0)
        face_center_y = float(largest_face[1]) + (float(largest_face[3]) / 2.0)
        center_distance = (
            abs(face_center_x - (width / 2.0)) / max(1.0, width / 2.0)
            + abs(face_center_y - (height / 2.0)) / max(1.0, height / 2.0)
        ) / 2.0
        center_bonus = max(0.0, 1.0 - center_distance) * 180.0
        score += 10000.0 + (face_count * 500.0) + min(face_area_ratio, 0.5) * 5000.0 + center_bonus
        selection_label = f"检测到 {face_count} 张人脸"
    elif person_count:
        largest_person = max(people, key=lambda rect: int(rect[2]) * int(rect[3]))
        person_area_ratio = (float(largest_person[2]) * float(largest_person[3])) / frame_area
        score += 5000.0 + (person_count * 280.0) + min(person_area_ratio, 0.8) * 1800.0
        selection_label = f"检测到 {person_count} 个人物"
    else:
        selection_label = "未检测到明显人物，已选择画质较优画面"

    return {
        "score": round(float(score), 3),
        "face_count": face_count,
        "person_count": person_count,
        "quality_score": round(float(quality_score), 3),
        "selection_label": selection_label,
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(json.dumps({"error": "missing image path"}, ensure_ascii=False), file=sys.stderr)
        return 2
    try:
        payload = score_poster_candidate_opencv(args[0])
    except Exception:
        payload = score_poster_candidate_fallback(args[0])
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

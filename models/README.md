# models/

Pretrained weight files go here. They are not committed to git.
Each module's doc (`docs/modules/M<n>.md`) lists the exact file names and download links.

| File | Module | Source |
|---|---|---|
| `ball_track_model.pt` | M2 ball tracking (TrackNet) | [yastrebksv/TrackNet](https://github.com/yastrebksv/TrackNet) README, Google Drive id `1XEYZ4myUN7QT-NeBYJI0xteLsvs-ZAOl` |
| `bounce_model.cbm` | M2 bounce detection (CatBoost) | [yastrebksv/TennisProject](https://github.com/yastrebksv/TennisProject) README, Google Drive id `1Eo5HDnAQE8y_FbOftKZ8pjiojwuy2BmJ` |
| `court_model.pt` | M3 court keypoints (TennisCourtDetector) | [yastrebksv/TennisCourtDetector](https://github.com/yastrebksv/TennisCourtDetector) README, Google Drive id `1f-Co64ehgq4uddcQm1aFBDtbnyZhQvgG` |
| `yolov8s.pt` | M4 player detection (YOLOv8s, COCO) | Downloaded automatically by Ultralytics on first run |

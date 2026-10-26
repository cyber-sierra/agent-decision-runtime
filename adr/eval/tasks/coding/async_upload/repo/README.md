# uploads

A small async upload service. `UploadService.handle_upload` accepts a file,
answers 202 straight away and finishes the upload in the background. An upload's
status goes `accepted` -> `processing` -> `completed` (or `failed`).

Run the tests with `python -m pytest -q`.

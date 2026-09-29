from PIL import Image

from app import sheets


def test_pose_matches_sheet_size(tmp_path):
    for sheet in (sheets.FACE, sheets.BODY):
        with Image.open(sheets.draw_pose(sheet, tmp_path)) as im:
            assert im.size == (sheet.width, sheet.height)
            assert im.getbbox()  # something was drawn


def test_views_are_cut_from_sheets(tmp_path):
    face = tmp_path / "face.png"
    Image.new("RGB", (sheets.FACE.width, sheets.FACE.height)).save(face)
    views = sheets.views(face, sheets.FACE)
    assert list(views) == ["front", "three_quarter", "side"]
    for p in views.values():
        w, h = Image.open(p).size
        assert abs(w - h) <= 2  # square face crops
    # A new sheet version replaces the cached crops.
    Image.new("RGB", (sheets.FACE.width, sheets.FACE.height), "white").save(face)
    assert sheets.views(face, sheets.FACE)["front"] != views["front"]
    assert not views["front"].exists()


def test_single_images_stand_in_for_every_view(tmp_path):
    body = tmp_path / "body.png"
    Image.new("RGB", (832, 1216)).save(body)
    assert set(sheets.views(body, sheets.BODY).values()) == {body}


def test_sheet_workflow_uses_openpose_and_canvas(tmp_path):
    from app import comfy
    pose, mask = tmp_path / "pose.png", tmp_path / "mask.png"
    job = comfy.Job("p", "n", sheets.BODY.width, sheets.BODY.height, seed=1,
                    control=comfy.Control(pose, "noob_openpose.safetensors"), canvas_mask=mask,
                    sampling=comfy.QUALITY_SAMPLING)
    nodes = comfy.build_workflow(job, {pose: "pose.png", mask: "mask.png"}).values()
    types = [n["class_type"] for n in nodes]
    assert "ControlNetApplyAdvanced" in types and types.count("KSamplerAdvanced") == 2
    first, second = (n["inputs"] for n in nodes if n["class_type"] == "KSamplerAdvanced")
    assert first["end_at_step"] == second["start_at_step"] > 0
    assert second["add_noise"] == "disable"


def test_face_init_is_cut_from_the_body_sheet(tmp_path):
    body = tmp_path / "body.png"
    im = Image.new("RGB", (sheets.BODY.width, sheets.BODY.height), "white")
    # Paint the front figure's head red: it must end up around the front face view's nose.
    cw = sheets.BODY.cell_width
    nx, ny = sheets.BODY.poses[0][sheets.NOSE]
    im.paste((255, 0, 0), (int(nx * cw) - 10, int(ny * sheets.BODY.height) - 10,
                           int(nx * cw) + 10, int(ny * sheets.BODY.height) + 10))
    im.save(body)
    init = Image.open(sheets.face_init(body, tmp_path / "init.png"))
    assert init.size == (sheets.FACE.width, sheets.FACE.height)
    fx, fy = sheets.FACE.poses[0][sheets.NOSE]
    assert init.getpixel((int(fx * sheets.FACE.cell_width), int(fy * sheets.FACE.height)))[:3] == (255, 0, 0)


def test_the_face_sheets_heads_go_back_onto_the_body(tmp_path):
    """The reverse of face_init: a head painted in a face cell lands on the body view it came from."""
    body = tmp_path / "body.png"
    Image.new("RGB", (sheets.BODY.width, sheets.BODY.height), (128, 128, 128)).save(body)
    face = Image.new("RGB", (sheets.FACE.width, sheets.FACE.height), (150, 150, 150))  # its own background
    fw = sheets.FACE.cell_width
    for i in range(3):
        nx, ny = sheets.FACE.poses[i][sheets.NOSE]
        face.paste((200, 30, 30), (int((i + nx) * fw) - 40, int(ny * sheets.FACE.height) - 40,
                                   int((i + nx) * fw) + 40, int(ny * sheets.FACE.height) + 40))
    face.save(tmp_path / "face.png")
    out = sheets.heads_to_body(body, tmp_path / "face.png", tmp_path / "out.png")
    im = Image.open(out)
    bw = sheets.BODY.cell_width
    for j, view in enumerate(sheets.BODY.views):
        nx, ny = sheets.BODY.poses[j][sheets.NOSE] if sheets.NOSE in sheets.BODY.poses[j] else (0.5, 0.14)
        pixel = im.getpixel((int((j + nx) * bw), int(ny * sheets.BODY.height)))
        assert (pixel[0] > 180) == (view != "back"), view  # front and side get a face; the back doesn't
    assert im.getpixel((5, 5)) == (128, 128, 128)  # the face sheet's background is not pasted

"""Reference drawing for the geodesic-ball case in ../cases.yaml (a generator script).

The benchmark report compares each model's drawing with this one, edge by edge and per layer.
Expected: 480 edges, 207 on layer 1 (front) and 273 on layer 2 (back).
"""

import math

RADIUS_MM = 70.0  # ball radius
SUBDIVISIONS = 2  # each step splits every triangle into 4 (2 -> 320 triangles)
YAW_DEG = 30.0  # turn about the vertical axis
TILT_DEG = 20.0  # then tilt the top towards the viewer
CAMERA_MM = 400.0  # distance from the camera to the ball's centre


def normalize(v):
    n = math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2)
    return (v[0] / n, v[1] / n, v[2] / n)


def icosphere(levels):
    t = (1 + math.sqrt(5)) / 2
    corners = [
        (-1, t, 0), (1, t, 0), (-1, -t, 0), (1, -t, 0),
        (0, -1, t), (0, 1, t), (0, -1, -t), (0, 1, -t),
        (t, 0, -1), (t, 0, 1), (-t, 0, -1), (-t, 0, 1),
    ]  # fmt: skip
    verts = [normalize(v) for v in corners]
    faces = [
        (0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11),
        (1, 5, 9), (5, 11, 4), (11, 10, 2), (10, 7, 6), (7, 1, 8),
        (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8), (3, 8, 9),
        (4, 9, 5), (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1),
    ]  # fmt: skip
    for _ in range(levels):
        cache: dict[tuple[int, int], int] = {}
        new_faces = []

        def mid(a, b, cache=cache):
            key = (min(a, b), max(a, b))
            if key not in cache:
                pa, pb = verts[a], verts[b]
                verts.append(normalize(tuple((pa[k] + pb[k]) / 2 for k in range(3))))
                cache[key] = len(verts) - 1
            return cache[key]

        for a, b, c in faces:
            ab, bc, ca = mid(a, b), mid(b, c), mid(c, a)
            new_faces += [(a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)]
        faces = new_faces
    return verts, faces


def turn(v):
    """Yaw about the vertical (y) axis, then tilt the top towards the camera (+z)."""
    x, y, z = v
    a, b = math.radians(YAW_DEG), math.radians(TILT_DEG)
    x, z = x * math.cos(a) + z * math.sin(a), -x * math.sin(a) + z * math.cos(a)
    y, z = y * math.cos(b) - z * math.sin(b), y * math.sin(b) + z * math.cos(b)
    return (x, y, z)


def generate(d):
    cx, cy = d.center
    front, back = d.layer(1, name="front"), d.layer(2, name="back")
    verts, faces = icosphere(SUBDIVISIONS)
    pts = [tuple(c * RADIUS_MM for c in turn(v)) for v in verts]  # camera at (0, 0, CAMERA_MM)

    def faces_camera(face):
        a, b, c = (pts[i] for i in face)
        u = tuple(b[k] - a[k] for k in range(3))
        w = tuple(c[k] - a[k] for k in range(3))
        n = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
        m = tuple((a[k] + b[k] + c[k]) / 3 for k in range(3))
        if sum(n[k] * m[k] for k in range(3)) < 0:  # make the normal point outwards
            n = tuple(-x for x in n)
        to_camera = (-m[0], -m[1], CAMERA_MM - m[2])  # from the face to the camera point
        return sum(n[k] * to_camera[k] for k in range(3)) > 0

    seen: dict[tuple[int, int], bool] = {}  # edge -> True when one of its faces faces the camera
    for face in faces:
        facing = faces_camera(face)
        for a, b in ((face[0], face[1]), (face[1], face[2]), (face[2], face[0])):
            key = (min(a, b), max(a, b))
            seen[key] = seen.get(key, False) or facing

    def project(p):
        f = CAMERA_MM / (CAMERA_MM - p[2])
        return (cx + p[0] * f, cy - p[1] * f)

    for (i, j), visible in sorted(seen.items()):
        (front if visible else back).line(*project(pts[i]), *project(pts[j]))

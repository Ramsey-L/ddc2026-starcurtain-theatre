"""Parametric costume prototypes, millimetres; fit must be checked on the actual dog."""
from pathlib import Path
import json
import math
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / '_deps'))
import numpy as np
import trimesh
from shapely import affinity
from shapely.geometry import Point, Polygon, box


def ellipse(width, depth):
    return affinity.scale(Point(0, 0).buffer(1, quad_segs=64), width / 2, depth / 2)


def rounded_rect(width, height, radius, x=0, y=0):
    return box(x - width / 2 + radius, y - height / 2 + radius,
               x + width / 2 - radius, y + height / 2 - radius).buffer(radius, quad_segs=12)


def solid(polygon, height, z=0):
    mesh = trimesh.creation.extrude_polygon(polygon, height=height, engine='earcut')
    mesh.apply_translation([0, 0, z])
    return mesh


def combine(*meshes):
    return trimesh.boolean.union(list(meshes), engine='manifold')


def connected_components(mesh):
    parents = list(range(len(mesh.faces)))
    def find(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index
    for left, right in mesh.face_adjacency:
        parents[find(int(left))] = find(int(right))
    return len({find(i) for i in range(len(parents))})


def star_points(radius=17, inner=8):
    return [(math.cos(math.pi / 2 + i * math.pi / 5) * (radius if i % 2 == 0 else inner),
             math.sin(math.pi / 2 + i * math.pi / 5) * (radius if i % 2 == 0 else inner)) for i in range(10)]


BOW = [(-34, -15), (-10, -7), (0, -8), (10, -7), (34, -15), (31, 0),
       (34, 15), (10, 7), (0, 8), (-10, 7), (-34, 15), (-31, 0)]


def make_parts():
    cavity = ellipse(50.2, 41.2)
    brim = ellipse(86, 68).difference(cavity)
    for x in (-33.5, 33.5):
        brim = brim.difference(rounded_rect(3, 13, .7, x=x))
    tube = ellipse(53, 44).difference(cavity)
    hat = combine(solid(brim, 1.6), solid(tube, 30.4, z=1.2))
    plug = ellipse(49.8, 40.8).difference(ellipse(47.4, 38.4))
    cap = combine(solid(ellipse(54, 45), 1.4), solid(plug, 2.2, z=1.2))
    bow_polygon = Polygon(BOW).buffer(.8).buffer(-.8)
    for x in (-18, 18):
        bow_polygon = bow_polygon.difference(rounded_rect(3, 13, .7, x=x))
    bow = combine(solid(bow_polygon, 3), solid(rounded_rect(22, 16, 2), 1.9, z=2.7))
    badge_polygon = Point(0, 0).buffer(21, quad_segs=64)
    for x in (-17.5, 17.5):
        badge_polygon = badge_polygon.difference(Point(x, 0).buffer(1.3, quad_segs=20))
    badge = combine(solid(badge_polygon, 2), solid(Polygon(star_points()), 1.4, z=1.8))
    coupon = solid(tube, 2)
    # Nominal plug clearance is 0.2 mm per side; actual printed fit needs a coupon.
    assert cavity.contains(ellipse(49.8, 40.8))
    return {'01_hat_body_brim': hat, '02_hat_top_cap': cap, '03_bow_tie': bow,
            '04_star_badge': badge, '05_optional_fit_ring': coupon}


def write_patterns():
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.patches import Ellipse, Polygon as MPolygon, Rectangle, PathPatch
    from matplotlib.path import Path as MPath

    for kind in ('paper_fit', 'cape_pattern'):
        fig = plt.figure(figsize=(210 / 25.4, 297 / 25.4))
        ax = fig.add_axes([0, 0, 1, 1])
        ax.set_xlim(0, 210)
        ax.set_ylim(297, 0)
        ax.set_aspect('equal')
        ax.axis('off')
        ax.text(15, 15, 'THEATRE PUP - ' + kind.upper(), fontsize=10)
        ax.text(15, 22, 'A4 / 100% scale / mm / paper fitting prototype', fontsize=8)
        if kind == 'paper_fit':
            for w, h, color, style in ((86, 68, 'black', '-'), (53, 44, 'gray', '--')):
                ax.add_patch(Ellipse((105, 65), w, h, fill=False, edgecolor=color, linestyle=style))
            for x in (-33.5, 33.5):
                ax.add_patch(Rectangle((105 + x - 1.5, 65 - 6.5), 3, 13, fill=False))
            ax.text(105, 107, 'HAT FOOTPRINT: 86 x 68', ha='center', fontsize=8)
            ax.add_patch(MPolygon(np.asarray(BOW) + [105, 155], fill=False))
            ax.text(105, 178, 'BOW: 68 x 30', ha='center', fontsize=8)
            ax.add_patch(Ellipse((105, 220), 42, 42, fill=False))
            ax.add_patch(MPolygon(np.asarray(star_points()) + [105, 220], fill=False))
            ax.text(105, 249, 'BADGE: diameter 42', ha='center', fontsize=8)
        else:
            vertices = [(50, 38), (160, 38), (168, 73), (190, 125),
                        (105, 160), (20, 125), (42, 73), (50, 38), (50, 38)]
            codes = [MPath.MOVETO, MPath.LINETO, MPath.CURVE3, MPath.CURVE3,
                     MPath.CURVE3, MPath.CURVE3, MPath.CURVE3, MPath.CURVE3, MPath.CLOSEPOLY]
            ax.add_patch(PathPatch(MPath(vertices, codes), fill=False))
            for x in (60, 150):
                ax.plot([x - 7, x + 7], [47, 47], '--', color='gray')
            ax.text(105, 89, 'SHORT BACK DRAPE', ha='center', fontsize=9)
            ax.text(105, 98, 'Top width 110 / max width 170', ha='center', fontsize=8)
            ax.text(105, 107, 'Adjust after paper fitting', ha='center', fontsize=8)
            ax.add_patch(Rectangle((22, 190), 165, 8, fill=False))
            ax.text(105, 206, 'HAT RIBBON: 165 x 8, trim overlap to fit', ha='center', fontsize=8)
            ax.text(15, 225, 'Use thin fabric. Attach to a soft torso harness.', fontsize=8)
            ax.text(15, 232, 'Keep sensors, vents, joints and controls clear.', fontsize=8)
            ax.text(15, 239, 'Cut paper first; add your own seam allowance.', fontsize=8)
        ax.plot([20, 120], [275, 275], color='black')
        ax.plot([20, 20], [272, 278], color='black')
        ax.plot([120, 120], [272, 278], color='black')
        ax.text(70, 284, 'Check this line measures 100 mm', ha='center', fontsize=8)
        fig.savefig(ROOT / (kind + '_A4.pdf'))
        fig.savefig(ROOT / (kind + '_A4.svg'))
        plt.close(fig)


def render_parts(parts):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.colors import to_rgb
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    fig = plt.figure(figsize=(14, 8), facecolor='#faf6ee')
    colors = ['#263855', '#263855', '#bb3248', '#d7a649', '#8796a8']
    titles = ['Hat body + brim', 'Hat top (printing side up)', 'Bow tie', 'Star badge', 'Optional fit ring']
    for i, (name, mesh) in enumerate(parts.items()):
        ax = fig.add_subplot(2, 3, i + 1, projection='3d', facecolor='#faf6ee')
        lighting = np.asarray([-.3, -.5, 1.0])
        lighting /= np.linalg.norm(lighting)
        brightness = np.clip(.65 + .35 * (mesh.face_normals @ lighting), .25, 1)
        face_colors = np.tile(to_rgb(colors[i]), (len(mesh.faces), 1))
        if name == '04_star_badge':
            face_colors[mesh.triangles_center[:, 2] <= 2.001] = to_rgb('#263855')
        face_colors *= brightness[:, None]
        ax.add_collection3d(Poly3DCollection(mesh.triangles, facecolors=face_colors, edgecolor='none', alpha=1))
        bounds = mesh.bounds
        center = bounds.mean(axis=0)
        radius = max(mesh.extents) / 2 * 1.1
        ax.set_xlim(center[0] - radius, center[0] + radius)
        ax.set_ylim(center[1] - radius, center[1] + radius)
        ax.set_zlim(-radius * .15, radius * 1.3)
        ax.set_box_aspect((1, 1, .7))
        ax.view_init(elev=28, azim=-55)
        ax.set_axis_off()
        ax.set_title(titles[i], fontsize=11)
    fig.suptitle('THEATRE PUP | PRINTABLE PROTOTYPES | mm', fontsize=17)
    fig.text(.69, .25, 'All parts: flat face on bed\nFit on paper before printing\nHat cap is a separate piece', fontsize=12)
    fig.savefig(ROOT / 'print-parts-preview.png', dpi=150)
    plt.close(fig)


def main():
    out = ROOT / 'STL'
    out.mkdir(exist_ok=True)
    parts = make_parts()
    report = {'units': 'mm', 'fit_status': 'unverified_on_actual_robot',
              'material_density_assumption_g_per_cm3': 1.24, 'parts': []}
    for name, mesh in parts.items():
        assert mesh.is_watertight and mesh.is_volume and mesh.volume > 0, name
        assert connected_components(mesh) == 1, name
        assert abs(mesh.bounds[0, 2]) < 1e-5, name
        filename = out / (name + '.stl')
        mesh.export(filename)
        loaded = trimesh.load_mesh(filename)
        assert loaded.is_watertight and loaded.is_volume, name
        report['parts'].append(dict(name=name, dimensions_mm=np.round(mesh.extents, 3).tolist(),
                                    solid_volume_cm3=round(mesh.volume / 1000, 3),
                                    assumed_material_mass_g=round(mesh.volume / 1000 * 1.24, 2),
                                    watertight=True, connected_components=1))
    report['four_parts_assumed_mass_g'] = round(sum(p['assumed_material_mass_g'] for p in report['parts'][:4]), 2)
    write_patterns()
    render_parts(parts)
    (ROOT / 'geometry-check.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

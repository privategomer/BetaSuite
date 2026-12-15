# BetaSuite shipped defaults
# See CONFIG_REFERENCE.md. Set overrides in betaconfig_local.py.

from copy import deepcopy as _deepcopy

# --- Detector backend ---------------------------------------------------

detector_backend = {
    'selected': 'nudenet_v3',

    # Shared backend defaults
    'defaults': {
        'nn_batch_size': 2,
    },

    'nudenet_v3': {
        'model_variant': '320n',
        'nn_batch_size': 4,
        'candidate_floor': 0.15,
        'nms_iou': 0.45,
        'nms_mode': 'per_class',

        # Structure profiles
        'profiles': {
            'default': 'scene',
            'match_on': 'short_shot_fraction',
            'variants': {
                'quick_cut': {
                    'min_short_shot_fraction': 0.125,
                    'video_censor_fps': 18,
                    'item_overrides': {
                        'exposed_breast': { 'track_max_gap': 0.8,
                                            'interpolation_max_gap': 0.14,
                                            'time_safety': 0.06,
                                            'min_track_hits': 2,
                                            'paired_style_max_age': 0.25,
                                            'style_min_dwell_seconds': 2.5 },
                        'exposed_vulva':  { 'track_max_gap': 0.6,
                                            'interpolation_max_gap': 0.14,
                                            'time_safety': 0.06,
                                            'min_track_hits': 2,
                                            'style_min_dwell_seconds': 2.5 },
                        'covered_vulva':  { 'track_max_gap': 0.20,
                                            'interpolation_max_gap': 0.14,
                                            'time_safety': 0.06,
                                            'min_track_hits': 2,
                                            'style_min_dwell_seconds': 2.5 },
                    },
                },
                'compilation': {
                    'manual_only': True,
                    'item_overrides': {
                        'exposed_breast': { 'track_max_gap': 3,
                                            'interpolation_max_gap': 0.5,
                                            'paired_style_max_age': 0.6,
                                            'style_min_dwell_seconds': 4.0 },
                        'exposed_vulva':  { 'track_max_gap': 4.0,
                                            'interpolation_max_gap': 4.0,
                                            'style_min_dwell_seconds': 4.0 },
                        'covered_vulva':  { 'track_max_gap': 4.0,
                                            'interpolation_max_gap': 4.0,
                                            'style_min_dwell_seconds': 4.0 },
                    },
                },
                'split_screen': {
                    'manual_only': True,
                    'item_overrides': {
                        'exposed_breast': { 'track_max_gap': 12,
                                            'interpolation_max_gap': 0.8,
                                            'match_distance_multiplier': 0.8,
                                            'paired_style': True,
                                            'paired_style_max_distance': 0.9,
                                            'paired_style_tiebreak_margin': 0.12,
                                            'paired_style_max_age': 0.5,
                                            'style_min_dwell_seconds': 6.0 },
                        'exposed_vulva':  { 'track_max_gap': 12,
                                            'interpolation_max_gap': 4.0,
                                            'match_distance_multiplier': 3,
                                            'style_min_dwell_seconds': 6.0 },
                        'covered_vulva':  { 'track_max_gap': 4.0,
                                            'interpolation_max_gap': 4.0,
                                            'match_distance_multiplier': 1.0,
                                            'style_min_dwell_seconds': 6.0 },
                    },
                },
                'scene': {
                    'item_overrides': {
                        'exposed_breast': { 'track_max_gap': 6,
                                            'interpolation_max_gap': 1.0,
                                            'style_min_dwell_seconds': 3.0 },
                        'exposed_vulva':  { 'track_max_gap': 8.0,
                                            'interpolation_max_gap': 8.0,
                                            'style_min_dwell_seconds': 3.0 },
                        'covered_vulva':  { 'track_max_gap': 8.0,
                                            'interpolation_max_gap': 8.0,
                                            'style_min_dwell_seconds': 3.0 },
                    },
                },
                'jav': {
                    'manual_only': True,
                    'item_overrides': {
                        'exposed_breast': { 'track_max_gap': 6,
                                            'interpolation_max_gap': 1.0,
                                            'style_min_dwell_seconds': 3.0 },
                    },
                },
            },
        },

        # Class promotion
        'class_promotion': {
            'exposed_vulva': [
                { 'from': 'covered_vulva', 'min_prob': 0.25, 'require_rendered_target': True,
                  'requires': [
                      { 'label': 'exposed_penis', 'min_prob': 0.25, 'overlap': 'anywhere' },
                  ] },
            ],
        },

        # Class suppression
        'class_suppression': {
            'face_femme': [
                { 'suppressed_by': 'face_masc', 'condition': '640m_face_thresholds', 'min_iou': 0.95 },
            ],
            'exposed_breast': [
                { 'suppressed_by': 'exposed_buttocks', 'margin': 0.133, 'min_iou': 0.175 },
                { 'suppressed_by': 'covered_breast',   'margin': 0.081, 'min_iou': 0.425 },
            ],
            'exposed_vulva': [
                { 'suppressed_by': 'covered_vulva', 'margin': 0.065, 'min_iou': 0.425 },
            ],
        },

        'class_suppression_refused': [],

        'variants': {
            '640m': {
                'item_overrides': {
                    'exposed_armpits': { 'min_prob': 0.35 },
                    'exposed_chest': { 'min_prob': 0.40 },
                    'exposed_feet': { 'min_prob': 0.186 },
                    'exposed_penis': { 'min_prob': 0.292 },
                    'face_masc': { 'min_prob': 0.14 },
                },
            },
        },

        # Per-label detection and tracking
        'item_overrides': {
            'covered_anus': { 'min_prob': 0.35 },
            'covered_armpits': { 'min_prob': 0.35 },
            'covered_belly': { 'min_prob': 0.222 },
            'covered_breast': { 'min_prob': 0.35 },
            'covered_buttocks': { 'min_prob': 0.256 },
            'covered_feet': { 'min_prob': 0.197 },
            'exposed_anus': { 'min_prob': 0.35 },
            'exposed_armpits': { 'min_prob': 0.266 },
            'exposed_belly': { 'min_prob': 0.30 },
            'exposed_buttocks': { 'min_prob': 0.316 },
            'exposed_chest': { 'min_prob': 0.35 },
            'exposed_feet': { 'min_prob': 0.35 },
            'exposed_penis': { 'min_prob': 0.35 },
            'face_femme': { 'min_prob': 0.30 },
            'face_masc': { 'min_prob': 0.35 },
            'exposed_vulva': {
                'min_prob': 0.17,
                'time_safety': 0.16,
                'height_area_safety': 0.07,
                'width_area_safety': 0.00,
                'interpolation_max_gap': 3.6,
                'track_max_gap': 43.2,
                'position_smoothing': 0.85,
                'paired_style': False,
                'min_track_hits': 2,
                'confirm_score': 0.5,
                'match_distance_multiplier': 3,
            },
            'exposed_breast': {
                'min_prob': 0.19,
                'time_safety': 0.17,
                'width_area_safety': 0.00,
                'height_area_safety': 0.07,
                'interpolation_max_gap': 0.15,
                'track_max_gap': 0.17,
                'paired_style': True,
                'paired_style_max_age': 0.8,
                'min_track_hits': 2,
                'confirm_score': 0.7,
                'position_smoothing': 0.70,
                'match_distance_multiplier': 2.0,
            },
            'covered_vulva': {
                'min_prob': 0.36,
                'time_safety': 0.16,
                'height_area_safety': 0.00,
                'width_area_safety': 0.00,
                'interpolation_max_gap': 3.6,
                'track_max_gap': 43.2,
                'paired_style': False,
                'min_track_hits': 2,
                'match_distance_multiplier': 3,
                'position_smoothing': 0.75,
            },
        },
    },

    'retinanet_v2': {
        'picture_sizes': [ 1280 ],
        'nn_batch_size': 2,

        # Structure profiles
        'profiles': {
            'default': 'scene',
            'match_on': 'short_shot_fraction',
            'variants': {
                'quick_cut': {
                    'min_short_shot_fraction': 0.125,
                    'video_censor_fps': 18,
                },
                'compilation': { 'manual_only': True },
                'split_screen': { 'manual_only': True },
                'scene': {},
                'jav': {
                    'manual_only': True,
                    'item_overrides': {
                        'exposed_breast': { 'track_max_gap': 6,
                                            'interpolation_max_gap': 1.0,
                                            'style_min_dwell_seconds': 3.0 },
                    },
                },
            },
        },

        'class_suppression': {
            'exposed_breast': [
                { 'suppressed_by': 'covered_breast',   'margin': 0.10, 'min_iou': 0.55 },
                { 'suppressed_by': 'face_femme',       'margin': 0.10, 'min_iou': 0.30 },
                { 'suppressed_by': 'face_masc',        'margin': 0.14, 'min_iou': 0.75 },
                { 'suppressed_by': 'exposed_belly',    'margin': 0.12, 'min_iou': 0.12 },
                { 'suppressed_by': 'exposed_buttocks', 'margin': 0.13, 'min_iou': 0.30 },
                { 'suppressed_by': 'exposed_chest',    'margin': 0.14, 'min_iou': 0.85 },
                { 'suppressed_by': 'exposed_penis',    'margin': 0.10, 'min_iou': 0.70 },
            ],
            'exposed_vulva': [
                { 'suppressed_by': 'exposed_anus',    'margin': 0.17, 'min_iou': 0.125 },
                { 'suppressed_by': 'covered_vulva',   'margin': 0.14, 'min_iou': 0.35 },
                { 'suppressed_by': 'face_masc',       'margin': 0.12, 'min_iou': 0.30 },
                { 'suppressed_by': 'exposed_armpits', 'margin': 0.14, 'min_iou': 0.60 },
            ],
        },

        'item_overrides': {
            'exposed_vulva': {
                'min_prob': 0.21,
                'time_safety': 0.27,
                'height_area_safety': 0.00,
                'width_area_safety': 0.00,
                'interpolation_max_gap': 1.2,
                'track_max_gap': 7.2,
                'paired_style': True,
                'match_distance_multiplier': 1.25,
                'min_track_hits': 2,
            },
            'exposed_breast': {
                'min_prob': 0.37,
                'time_safety': 0.35,
                'width_area_safety': 0.00,
                'height_area_safety': 0.00,
                'interpolation_max_gap': 0.5,
                'track_max_gap': 13.5,
                'paired_style': True,
                'min_track_hits': 2,
            },
        },
    },
}

# --- Per-item style and shape overrides ----------------------------------

item_overrides = {
    'covered_vulva': {
        'censor_shape': 'ellipse',
        'censor_style': [
            { 'type': 'blur', 'method': 'box', 'strength': 70, 'feather': 0.10, 'weight': 33.34, 'width_area_safety': 0.00, 'height_area_safety': 0.10 },
            { 'type': 'blur', 'method': 'box', 'strength': 85, 'feather': 0.15, 'weight': 33.33, 'width_area_safety': 0.00, 'height_area_safety': 0.10 },
            { 'type': 'blur', 'method': 'box', 'strength': 100, 'feather': 0.20, 'weight': 33.33, 'width_area_safety': 0.00, 'height_area_safety': 0.10 },
        ],
    },

    'exposed_vulva': {
        'censor_shape': 'ellipse',
        'censor_style': [
            { 'type': 'blur', 'method': 'box', 'strength': 70, 'feather': 0.10, 'weight': 28.17, 'width_area_safety': 0.00, 'height_area_safety': 0.10 },
            { 'type': 'blur', 'method': 'box', 'strength': 85, 'feather': 0.15, 'weight': 28.17, 'width_area_safety': 0.00, 'height_area_safety': 0.10 },
            { 'type': 'blur', 'method': 'box', 'strength': 85, 'feather': 0.20, 'weight': 15.49, 'width_area_safety': -0.25, 'height_area_safety': 0.00 },
            { 'type': 'blur', 'method': 'box', 'strength': 100, 'feather': 0.20, 'weight': 28.17, 'width_area_safety': 0.00, 'height_area_safety': 0.10 },
        ],
    },

    'exposed_breast': {
        'censor_shape': 'circle',
        'censor_style': [

            # Blur (triple_box)
            { 'type': 'blur',  'method': 'triple_box', 'shape': 'ellipse', 'strength': 40, 'feather': 0.25, 'weight': 2.59, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'blur',  'method': 'triple_box', 'shape': 'ellipse', 'strength': 50, 'feather': 0.27, 'weight': 5.54, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'blur',  'method': 'triple_box', 'shape': 'ellipse', 'strength': 60, 'feather': 0.45, 'weight': 5.54, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'blur',  'method': 'triple_box', 'shape': 'ellipse', 'strength': 70, 'feather': 0.55, 'weight': 5.54, 'width_area_safety': -0.05, 'height_area_safety': -0.05 },
            { 'type': 'blur',  'method': 'triple_box', 'shape': 'ellipse', 'strength': 50, 'feather': 0.27, 'weight': 2.59, 'width_area_safety': -0.10, 'height_area_safety': -0.10 },
            { 'type': 'blur',  'method': 'triple_box', 'shape': 'ellipse', 'strength': 60, 'feather': 0.45, 'weight': 2.60, 'width_area_safety': -0.10, 'height_area_safety': -0.10 },

            # Pixel (mosaic)
            { 'type': 'pixel', 'pattern': 'mosaic',  'shape': 'ellipse', 'strength': 20, 'feather': 0.25, 'weight': 3.39, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'pixel', 'pattern': 'mosaic',  'shape': 'ellipse', 'strength': 30, 'feather': 0.27, 'weight': 6.78, 'width_area_safety':  0.10, 'height_area_safety':  0.10 },
            { 'type': 'pixel', 'pattern': 'mosaic',  'shape': 'ellipse', 'strength': 40, 'feather': 0.35, 'weight': 6.78, 'width_area_safety':  0.05, 'height_area_safety':  0.05 },
            { 'type': 'pixel', 'pattern': 'mosaic',  'shape': 'ellipse', 'strength': 50, 'feather': 0.45, 'weight': 6.78, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'pixel', 'pattern': 'mosaic',  'shape': 'ellipse', 'strength': 30, 'feather': 0.27, 'weight': 3.39, 'width_area_safety': -0.10, 'height_area_safety': -0.10 },
            { 'type': 'pixel', 'pattern': 'mosaic',  'shape': 'ellipse', 'strength': 40, 'feather': 0.35, 'weight': 3.38, 'width_area_safety': -0.10, 'height_area_safety': -0.10 },

            # Pixel (hex)
            { 'type': 'pixel', 'pattern': 'hex',     'shape': 'ellipse', 'strength': 20, 'feather': 0.25, 'weight': 3.39, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'pixel', 'pattern': 'hex',     'shape': 'ellipse', 'strength': 30, 'feather': 0.27, 'weight': 6.78, 'width_area_safety':  0.10, 'height_area_safety':  0.10 },
            { 'type': 'pixel', 'pattern': 'hex',     'shape': 'ellipse', 'strength': 40, 'feather': 0.35, 'weight': 6.78, 'width_area_safety':  0.05, 'height_area_safety':  0.05 },
            { 'type': 'pixel', 'pattern': 'hex',     'shape': 'ellipse', 'strength': 50, 'feather': 0.45, 'weight': 6.78, 'width_area_safety':  0.00, 'height_area_safety':  0.00 },
            { 'type': 'pixel', 'pattern': 'hex',     'shape': 'ellipse', 'strength': 30, 'feather': 0.27, 'weight': 3.39, 'width_area_safety': -0.10, 'height_area_safety': -0.10 },
            { 'type': 'pixel', 'pattern': 'hex',     'shape': 'ellipse', 'strength': 40, 'feather': 0.35, 'weight': 3.38, 'width_area_safety': -0.10, 'height_area_safety': -0.10 },

            # Vertical bars
            { 'type': 'bar', 'shape': 'box', 'color': (0, 0, 0), 'merge': 'none', 'thickness': 1.0,   'feather': 0.15,  'weight': 4.87, 'width_area_safety': -0.35, 'height_area_safety': 0.00 },
            { 'type': 'bar', 'shape': 'box', 'color': (0, 0, 0), 'merge': 'none', 'thickness': 1.0,   'feather': 0.15,  'weight': 4.87, 'width_area_safety': -0.45, 'height_area_safety': 0.00 },
            { 'type': 'bar', 'shape': 'box', 'color': (0, 0, 0), 'merge': 'none', 'thickness': 1.0,   'feather': 0.15,  'weight': 4.86, 'width_area_safety': -0.55, 'height_area_safety': 0.00 },
        ],
    },
}

# --- Hardware ------------------------------------------------------------

gpu_enabled = 0
cuda_device_id = 0
detection_prefetch_frames = 0
structure_scan_workers = 0

# Resource governor
governor = {
    'enabled': True,
    'memory_pressure_pct': 10,
    'memory_severe_pct': 40,
    'busy_cpu_pct': 67,
    'user_idle_seconds': 60,
    'battery_low_pct': 20,
    'detection_pace_max': 0.10,
}

video_censor_fps = 10

global_min_prob = 0.12

# --- Cross-size dedup ---------------------------------------------------

cross_size_dedup = {
    'enabled': True,
    'iou_threshold': 0.60,
}

# --- Shot-boundary (cut) detection --------------------------------------

shot_cut_detection_enabled = True
shot_cut_threshold = 0.40

shot_cut_burst_window = 0.35
shot_cut_burst_max_span = None
shot_cut_burst_keep = 'first'

# --- Resumability and rendering -----------------------------------------

detection_checkpoint_frames = 500
render_chunk_seconds = 180
render_workers = 0
render_decode_threads = None
render_worker_mb_per_megapixel = 200
render_memory_reserve_mb = 2048
render_chunk_container = 'mkv'
render_verify_frame_counts = True
render_motion_interpolation = True
render_motion_max_span_seconds = None
render_motion_collapse_max_growth = 1.15
render_motion_size_window_seconds = 0.25
ffmpeg_max_retries = 2
ffmpeg_retry_backoff_seconds = 5

# --- Encoding -----------------------------------------------------------

encode_video_codec = 'libx264'
encode_preset = 'fast'
encode_crf = 17

# --- Structure profile selection ----------------------------------------

profile_by_source_dir = {
    'scene':        'scene',
    'compilation':  'compilation',
    'quick-cut':    'quick_cut',
    'split-screen': 'split_screen',
    'jav':          'jav',
}
profile_by_path_pattern = None
force_structure_profile = None

# --- What gets censored -------------------------------------------------

items_to_censor = [
]

# --- Reverse mode -------------------------------------------------------

reverse = {
    'enabled': False,
    'frame_style': { 'type': 'blur', 'method': 'triple_box', 'strength': 7, 'dim': 0.4 },
    'empty_frame': 'passthrough',
    'fade_seconds': 0.25,
    'trigger': {
        'labels': None,
        'min_prob': 0.30,
        'hold_seconds': 0.5,
    },
    # Censor styles
    'censor': {
        'labels': None,
        'overrides': {},
    },
    # Clear windows
    'windows': {},
    # Person windows
    'person_windows': {
        'enabled': False,
        'male_labels': [ 'face_masc', 'exposed_chest' ],
        'female_labels': [ 'face_femme', 'exposed_breast', 'exposed_vulva' ],
        'evidence_min_prob': 0.40,
        'track_iou': 0.30,
        'track_max_gap_seconds': 1.0,
        'shrink': 0.02,
    },
}

# --- Person segmentation ------------------------------------------------

person_backend = {
    'selected': 'rf_detr_seg',
    'yolo11_seg': {
        'model_variant': 's',
        'picture_size': 640,
        'min_prob': 0.35,
        'nms_iou': 0.5,
        'batch_size': 4,
    },
    'rf_detr_seg': {
        'model_variant': 'nano',
        'min_prob': 0.35,
        'batch_size': None,
    },
}

# --- Confidence and safety defaults -------------------------------------

default_min_prob = 0.35
default_min_prob_continue = None
default_area_safety = 0
default_time_safety = 0.30

# --- Track confirmation -------------------------------------------------

default_min_track_hits = 1
default_confirm_score = None

# --- Geometry sanity filter ---------------------------------------------

default_min_area_fraction = None
default_max_area_fraction = None
default_min_aspect_ratio = None
default_max_aspect_ratio = None
default_geometry_action = { 'min': 'drop', 'max': 'clamp' }

# --- Tracking and smoothing defaults ------------------------------------

default_position_smoothing = 0.65
default_size_smoothing = None
default_interpolation_enabled = True
default_interpolation_max_gap = 0.5
default_style_min_dwell_seconds = 0.0
default_profile_enabled = True
default_paired_style_max_distance = 2.0
default_paired_style_tiebreak_margin = 0.25
default_paired_style_max_age = 1.0

# --- Censor style and shape defaults ------------------------------------

default_censor_style = { 'type': 'blur', 'method': 'triple_box', 'strength': 65 }
default_censor_shape = 'box'

type_default_shapes = {
    'bar': 'box',
}

censor_overlap_strategy = {
    'blur': 'single-pass',
    'bar': 'span',
    'pixel': 'single-pass',
    'sticker': 'none',
    'debug': 'none',
}

censor_scale_strategy = 'feature'

# Blur approximation
blur_fast_approximation = True
blur_approximation_min_kernel = 21
blur_edge_margin = True

# --- Input handling -----------------------------------------------------

move_completed_sources = False

# --- Cache and storage --------------------------------------------------

cache_dir = None
storage_delete_permanently = False

# --- Library catalog ----------------------------------------------------

catalog_scan_interval_seconds = 300

# --- Preview mode -------------------------------------------------------

preview_mode_enabled = False
preview_max_seconds = 20
preview_encode_preset = 'ultrafast'
preview_start_seconds = None
preview_random_slice = False

# --- Logging and stats --------------------------------------------------

logging_enabled = True
log_path = '../output/logs/betasuite.log'
log_level = 'debug'
console_level = 'info'
console_color = 'auto'
console_palette = 'standard'

stats_enabled = True
stats_path = '../output/stats/betasuite_stats.jsonl'

# --- Miscellaneous ------------------------------------------------------

debug_mode = 0
enable_betasuite_watermark = False
art_style = 'flat'
app_icon = 'censored_play'
tray_icon_shown = True
check_updates_on_launch = False

# --- Local overrides ----------------------------------------------------

# Processor defaults are captured before local overrides.
def _processor_defaults( *path, _snapshot=_deepcopy( { 'reverse': reverse, 'person_backend': person_backend } ) ):
    value = _snapshot
    for key in path:
        value = value[key]
    return _deepcopy( value )


def _missing_processor_tuning( path, expected=None ):
    if expected is None:
        import betautils_settings as _settings
        spec = _settings.find( path )
        bounds = { key: getattr( spec, key ) for key in ( 'minimum', 'maximum', 'min_open', 'max_open' ) }
        expected = f'{_settings._EXPECTED[spec.kind]} {_settings._range_text( bounds )}'.strip()
        if spec.nullable:
            expected += ' or None'
    return RuntimeError( f'{path} is missing from the supplied settings and betaconfig.py. Expected {expected}.' )


__import__( 'betautils_local' ).apply( globals() )

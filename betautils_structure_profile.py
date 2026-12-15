"""Video profile selection from one effective view of the settings."""

import fnmatch
import os
from dataclasses import dataclass


@dataclass( frozen=True )
class ProfileRules:
    """Profile rules for one backend, usable after the settings that supplied them change."""

    profiles: dict
    base_fps: float
    enabled: bool
    forced: str | None
    path_patterns: dict
    source_dirs: dict

    @property
    def variants( self ):
        return self.profiles.get( 'variants' ) or {}

    @classmethod
    def current( cls, backend_name=None ):
        import betaconfig
        import betautils_detector as bu_detector

        return cls( bu_detector.get_profiles( backend_name ), getattr( betaconfig, 'video_censor_fps', 9 ),
                    getattr( betaconfig, 'default_profile_enabled', True ),
                    getattr( betaconfig, 'force_structure_profile', None ),
                    getattr( betaconfig, 'profile_by_path_pattern', None ) or {},
                    getattr( betaconfig, 'profile_by_source_dir', None ) or {} )

    def path_profile( self, source_path ):
        if source_path:
            full = str( source_path )
            base = os.path.basename( full )
            for pattern, name in self.path_patterns.items():
                if fnmatch.fnmatch( full, pattern ) or fnmatch.fnmatch( base, pattern ):
                    return name if name in self.variants else None
        return None

    def folder_rule( self, source_path, uncensored_root=None ):
        from betautils_detector import _dir_key_parts, source_dir_parts

        if not self.source_dirs:
            return None, None
        parts = source_dir_parts( source_path, uncensored_root )
        if not parts:
            return None, None
        best_depth, best_name, best_key = 0, None, None
        for key, name in self.source_dirs.items():
            key_parts = _dir_key_parts( key )
            if parts[:len( key_parts )] == key_parts and len( key_parts ) > best_depth:
                best_depth, best_name, best_key = len( key_parts ), name, '/'.join( key_parts )
        if best_name is None or best_name not in self.variants:
            return None, None
        return best_name, best_key

    def declared( self, source_path ):
        from betautils_detector import Reason

        forced = self.forced
        # Explicit choices still apply when automatic profiles are disabled.
        if forced:
            if forced in self.variants:
                return forced, Reason( 'forced by --profile', 'forced' )
            return None, Reason( 'forced profile %r is not a variant'%(forced,), 'forced_unknown', requested=forced )
        by_path = self.path_profile( source_path )
        if by_path:
            return by_path, Reason( 'matched profile_by_path_pattern', 'path_pattern' )
        by_dir, matched_key = self.folder_rule( source_path )
        if by_dir:
            return by_dir, Reason( 'source folder %s/'%(matched_key,), 'source_folder', folder=matched_key )
        return None

    def measured( self, cuts_per_min, short_shot_fraction=None ):
        from betautils_detector import PROFILE_THRESHOLD_KEYS, Reason

        if not self.enabled:
            return None, Reason( 'profiles disabled', 'disabled' )
        if not self.variants:
            return None, Reason( 'backend has no profiles', 'no_profiles' )
        # Manual profiles can only be selected by a declaration.
        auto = { name: variant for name, variant in self.variants.items() if not variant.get( 'manual_only' ) }
        if not auto:
            return None, Reason( 'every profile is manual_only', 'all_manual' )

        default_name = self.profiles.get( 'default' )
        fallback = ( ( default_name, Reason( 'the configured default', 'default' ) )
                     if default_name in auto
                     else ( None, Reason( 'the default names no auto-selectable variant', 'default_unusable' ) ) )
        match_on = self.profiles.get( 'match_on', 'cuts_per_min' )
        threshold_key = PROFILE_THRESHOLD_KEYS.get( match_on )
        measured = short_shot_fraction if match_on == 'short_shot_fraction' else cuts_per_min
        if threshold_key is None or measured is None:
            return fallback

        # Keep declaration order for a tie at the highest cleared threshold.
        best_name, best_threshold = None, None
        for name, variant in auto.items():
            threshold = variant.get( threshold_key, 0 )
            if measured >= threshold and ( best_threshold is None or threshold > best_threshold ):
                best_name, best_threshold = name, threshold
        if best_name is not None:
            return best_name, Reason( 'measured %s'%(match_on,), 'measured', signal=match_on )
        return fallback

    def sample_fps( self, profile_name ):
        variant = self.variants.get( profile_name ) if profile_name else None
        return variant.get( 'video_censor_fps', self.base_fps ) if isinstance( variant, dict ) else self.base_fps

    def automatic_rates( self ):
        """Rates to allow for when no declaration decides and there is no measured window yet."""
        fallback, _ = self.measured( None )
        rates = { self.sample_fps( fallback ) }
        if self.enabled:
            rates.update( self.sample_fps( name ) for name, variant in self.variants.items()
                          if not variant.get( 'manual_only' ) )
        return rates

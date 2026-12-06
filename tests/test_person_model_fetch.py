"""
test_person_model_fetch.py - reverse mode's person model, fetched the
first time person windows run, and the person batch size picked by
device.

What each test prevents:
  - a run with person windows on refused, or failing per file, because
    the hosted person model was not downloaded beforehand
  - a model downloaded when nothing needs it (person windows off, the
    file already there), or a custom model path nobody can fetch passing
    validation
  - a fetch the job does not report, a failed fetch running files without
    their windows, a pause during the fetch lost
  - the automatic batch size giving the slower size for the device
"""

import os
import unittest
from unittest import mock

import cv2
import numpy as np

import betaconfig
import betautils_config as bu_config
import betautils_job as bu_job
import betautils_models as bu_models
import betautils_person as bu_person
import betautils_signals as bu_signals

from tests import protocol_schemas
from tests.test_job_runner import JobHarness
from tests.test_person_windows import Harness


class _Session:
    def __init__( self, *providers ):
        self.providers = list( providers )

    def get_providers( self ):
        return self.providers


class TestShippedDefault( Harness ):

    def test_the_default_person_model_is_rf_detr_seg_nano_with_an_automatic_batch( self ):
        from tests import config_harness as harness
        with harness.shipped():
            bu_config.invalidate_config_caches()
            self.assertEqual( bu_person.selected_backend_name(), 'rf_detr_seg' )
            resolved = bu_person.resolve_config()
            self.assertEqual( ( resolved['model_variant'], resolved['batch_size'] ), ( 'nano', None ) )
            self.assertEqual( bu_models.entry_for_path( resolved['model_path'] )['id'], 'rf-detr-seg-nano' )


class TestAutomaticBatch( Harness ):

    def setUp( self ):
        super().setUp()
        betaconfig.person_backend = { 'selected': 'rf_detr_seg', 'rf_detr_seg': { 'batch_size': None } }
        bu_config.invalidate_config_caches()

    def test_a_gpu_session_batches_four_and_the_processor_one( self ):
        self.assertEqual( bu_person.batch_size( session=_Session( 'CUDAExecutionProvider', 'CPUExecutionProvider' ) ),
                          bu_person.AUTO_BATCH_GPU )
        self.assertEqual( bu_person.batch_size( session=_Session( 'CPUExecutionProvider' ) ), bu_person.AUTO_BATCH_CPU )
        self.assertEqual( bu_person.batch_size( session=None ), bu_person.AUTO_BATCH_CPU )
        self.assertEqual( ( bu_person.AUTO_BATCH_GPU, bu_person.AUTO_BATCH_CPU ), ( 4, 1 ) )

    def test_a_set_batch_size_wins( self ):
        betaconfig.person_backend['rf_detr_seg']['batch_size'] = 3
        bu_config.invalidate_config_caches()
        self.assertEqual( bu_person.batch_size( session=_Session( 'CPUExecutionProvider' ) ), 3 )

    def test_a_session_that_cannot_say_counts_as_the_processor( self ):
        broken = mock.Mock( **{ 'get_providers.side_effect': RuntimeError( 'gone' ) } )
        self.assertEqual( bu_person.batch_size( session=broken ), bu_person.AUTO_BATCH_CPU )


class TestWhatIsFetched( Harness ):

    def setUp( self ):
        super().setUp()
        betaconfig.person_backend = { 'selected': 'rf_detr_seg', 'rf_detr_seg': { 'model_variant': 'nano' } }
        bu_config.invalidate_config_caches()
        self.path = bu_models.install_path( bu_models.entry( 'rf-detr-seg-nano' ) )
        self.assertFalse( os.path.exists( self.path ), "the test tree has no person model" )

    def test_the_selected_hosted_model_is_fetched_only_with_person_windows_on( self ):
        self.set_reverse( person_windows={ 'enabled': False } )
        self.assertIsNone( bu_person.model_to_fetch() )
        self.set_reverse()
        self.assertEqual( bu_person.model_to_fetch()['id'], 'rf-detr-seg-nano' )

    def test_a_model_already_there_is_not_fetched( self ):
        self.set_reverse()
        os.makedirs( os.path.dirname( self.path ), exist_ok=True )
        open( self.path, 'wb' ).close()
        self.addCleanup( os.remove, self.path )
        self.assertIsNone( bu_person.model_to_fetch() )

    def test_a_missing_hosted_model_passes_validation_and_a_custom_one_does_not( self ):
        self.set_reverse()
        def errors():
            bu_config.invalidate_config_caches()
            found = []
            bu_config._validate_person_backend( found )
            return found
        self.assertEqual( errors(), [] )
        betaconfig.person_backend['rf_detr_seg']['model_path'] = '/nowhere/mine.onnx'
        bu_config.invalidate_config_caches()
        self.assertIsNone( bu_person.model_to_fetch() )
        self.assertTrue( any( '/nowhere/mine.onnx' in error for error in errors() ) )


class TestTheJobFetchesIt( JobHarness ):

    def setUp( self ):
        super().setUp()
        self._saved = { name: getattr( betaconfig, name, None ) for name in ( 'reverse', 'person_backend' ) }
        betaconfig.reverse = { 'enabled': True, 'frame_style': { 'type': 'bar', 'color': ( 0, 0, 0 ) },
                               'censor': { 'labels': [ 'exposed_breast' ] },
                               'person_windows': { 'enabled': True } }
        betaconfig.person_backend = { 'selected': 'rf_detr_seg', 'rf_detr_seg': { 'model_variant': 'nano' } }
        bu_config.invalidate_config_caches()
        self.row = bu_models.entry( 'rf-detr-seg-nano' )
        self.path = bu_models.install_path( self.row )
        image = np.random.RandomState( 1 ).randint( 0, 256, ( 60, 80, 3 ), dtype=np.uint8 )
        cv2.imwrite( os.path.join( self.uncensored, 'p.png' ), image )
        patcher = mock.patch.object( bu_person, 'persons_for_imgs', return_value=[] )
        patcher.start()
        self.addCleanup( patcher.stop )

    def tearDown( self ):
        for name, value in self._saved.items():
            setattr( betaconfig, name, value )
        if os.path.exists( self.path ):
            os.remove( self.path )
        bu_config.invalidate_config_caches()
        super().tearDown()

    def fake_install( self, model_id, progress=None, should_stop=None ):
        self.assertEqual( model_id, 'rf-detr-seg-nano' )
        if progress:
            progress( 0, self.row['size'] )
            progress( self.row['size'], self.row['size'] )
        os.makedirs( os.path.dirname( self.path ), exist_ok=True )
        open( self.path, 'wb' ).close()
        return 'installed'

    def test_the_model_is_fetched_once_before_the_first_file_and_reported( self ):
        with mock.patch.object( bu_models, 'install', side_effect=self.fake_install ) as install:
            self.assertEqual( self.runner.run( self.job( 'p.png' ) ), bu_job.COMPLETED )
            self.runner.run( self.job( 'p.png' ) )
        install.assert_called_once()
        names = self.recorder.names()
        self.assertEqual( names[:3], [ 'state:running', 'decision0:person_model.fetch', 'file0:started' ] )
        self.assertEqual( self.recorder.of( 'job.decision' )[0]['params'],
                          { 'model': 'rf-detr-seg-nano', 'bytes': self.row['size'] } )
        downloads = [ data for data in self.recorder.of( 'job.progress' ) if data['stage'] == 'download' ]
        self.assertEqual( [ ( data['done'], data['total'] ) for data in downloads ],
                          [ ( 0, self.row['size'] ), ( self.row['size'], self.row['size'] ) ] )

    @protocol_schemas.needs_jsonschema
    def test_the_fetch_events_match_their_schemas( self ):
        with mock.patch.object( bu_models, 'install', side_effect=self.fake_install ):
            self.runner.run( self.job( 'p.png' ) )
        for name, data in self.recorder.events:
            if name in ( 'job.decision', 'job.progress' ):
                protocol_schemas.validate_event_data( name, data )

    def test_nothing_is_fetched_without_person_windows( self ):
        betaconfig.reverse['person_windows']['enabled'] = False
        bu_config.invalidate_config_caches()
        with mock.patch.object( bu_models, 'install' ) as install:
            self.assertEqual( self.runner.run( self.job( 'p.png' ) ), bu_job.COMPLETED )
        install.assert_not_called()

    def test_a_failed_fetch_stops_the_job_before_any_file( self ):
        failure = bu_models.ModelError( 'model.download_failed', model='rf-detr-seg-nano', reason='network' )
        with mock.patch.object( bu_models, 'install', side_effect=failure ):
            self.assertEqual( self.runner.run( self.job( 'p.png' ) ), bu_job.STOPPED )
        self.assertEqual( self.recorder.names(), [
            'state:running', 'decision0:person_model.fetch', 'error:model.download_failed', 'state:stopped' ] )
        self.assertEqual( self.recorder.of( 'job.state' )[-1]['code'], 'model.download_failed' )

    def test_a_pause_during_the_fetch_pauses_the_job( self ):
        def paused( model_id, progress=None, should_stop=None ):
            bu_signals.request_stop( bu_signals.PAUSE )
            self.assertTrue( should_stop() )
            raise bu_models.Stopped()
        with mock.patch.object( bu_models, 'install', side_effect=paused ):
            self.assertEqual( self.runner.run( self.job( 'p.png' ) ), bu_job.PAUSED )
        self.assertNotIn( 'file0:started', self.recorder.names() )


if __name__ == '__main__':
    unittest.main()

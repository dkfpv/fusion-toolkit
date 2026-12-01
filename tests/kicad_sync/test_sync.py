import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from kicad_fusion_sync import core, cli, model
from kicad_fusion_sync.sexpr import parse, canonical

UID1='11111111-1111-4111-8111-111111111111'
UID2='22222222-2222-4222-8222-222222222222'


def footprint(uid,ref,x,rot=0):
    return f'''  (footprint "Connector:Test" (layer "F.Cu") (uuid "{uid}") (at {x} 20 {rot})
      (property "Reference" "{ref}" (at 0 2 {rot}))
      (property "Value" "Quoted (text) \\"example\\"" (at 0 0 {rot}))
      (pad "1" smd rect (at 0 0 {rot}) (size 1 1) (layers "F.Cu"))
      (pad "2" smd rect (at 1 0 {rot}) (size 1 1) (layers "F.Cu"))
      (model "test.step" (offset (xyz 0 0 0)) (scale (xyz 1 1 1)) (rotate (xyz 0 0 0)))
    )'''


def board(x1=10,x2=30,rot=0):
    edges='\n'.join(f'(gr_line (start {a} {b}) (end {c} {d}) (stroke (width 0.1) (type default)) (layer "Edge.Cuts") (uuid "{i:08d}-aaaa-4aaa-8aaa-aaaaaaaaaaaa"))'
                    for i,(a,b,c,d) in enumerate([(0,0,50,0),(50,0,50,40),(50,40,0,40),(0,40,0,0)],1))
    return f'''(kicad_pcb (version 20260101) (generator "pcbnew")
      (general (thickness 1.6))
      (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
      (setup (pad_to_mask_clearance 0))
      {footprint(UID1,'J1',x1,rot)}
      {footprint(UID2,'J2',x2)}
      (segment (start 10 20) (end 30 20) (width 0.25) (layer "F.Cu") (net 0) (uuid "33333333-3333-4333-8333-333333333333"))
      {edges}
)'''


class FakeFusion:
    def __init__(self,path):
        self.path=path
        self.state=dict(ok=True,connected=True,document_name='Test',pcb_container='Test_PCBA',
                        kicad_pcb_path=str(path),occurrences=[],pcb_outline=dict(primitives=model.parse_edges(path.read_text())['edge_primitives']))
        for f in model.parse_footprints(path.read_text()):
            self.state['occurrences'].append(dict(name=f['ref'],component_name='test',kicad_uuid=f['uuid'],
                kicad_ref=f['ref'],kx_mm=f['expected_kx_mm'],ky_mm=f['expected_ky_mm'],z_mm=1.6,
                yaw_deg=f['rotation_deg'],is_flipped_z=False,is_pcb_substrate=False))
        self.calls=[]
    def __call__(self,action,payload=None,**kw):
        self.calls.append((action,copy.deepcopy(payload)))
        if action=='extract_pcb_state': return copy.deepcopy(self.state)
        if action=='tag_pcb_occurrences': return dict(ok=True,tagged_count=len(payload['tags']))
        if action=='update_board_outline':
            self.state['pcb_outline']['primitives']=copy.deepcopy(payload['interface']['edge_primitives'])
            if payload.get('export_opts') is not None:
                self.state['board_layers']=copy.deepcopy(payload['export_opts'])
            return dict(ok=True)
        if action=='apply_placements':
            for c in payload['changes']:
                o=next(o for o in self.state['occurrences'] if o['kicad_uuid']==c['uuid'])
                o.update({k:c[k] for k in ('kx_mm','ky_mm','yaw_deg')})
            return dict(ok=True)
        return dict(ok=True,connected=True,pcb_file=str(self.path))


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.pcb=Path(self.tmp.name)/'Test.kicad_pcb';self.pcb.write_text(board())
        self.fusion=FakeFusion(self.pcb)
        mock=patch.object(core,'call_fusion_bridge',self.fusion);mock.start();self.addCleanup(mock.stop)
        core.link_fusion_pcb(self.pcb)
    def diff(self): return core.diff_fusion_to_kicad(self.pcb)
    def move_fusion(self,index=0,x=12): self.fusion.state['occurrences'][index]['kx_mm']=x
    def test_saved_kicad_move_is_incoming_only(self):
        self.pcb.write_text(board(x1=15));d=self.diff()
        self.assertEqual(d['status'],'kicad_changed');self.assertEqual(d['moved_components'],[])
        before=self.pcb.read_bytes();core.push_fusion_to_kicad(self.pcb)
        self.assertEqual(before,self.pcb.read_bytes())
    def test_receive_preserves_occurrence_identity(self):
        self.pcb.write_text(board(x1=15));res=core.update_from_kicad(self.pcb)
        self.assertTrue(res['ok']);self.assertEqual(self.fusion.state['occurrences'][0]['kx_mm'],15)
        self.assertEqual(self.diff()['status'],'up_to_date')
        self.assertNotIn('import_board',[a for a,_ in self.fusion.calls])
    def test_send_preserves_copper_and_pad_geometry(self):
        before=parse(self.pcb.read_text());self.move_fusion();res=core.push_fusion_to_kicad(self.pcb)
        self.assertTrue(res['pushed']);after=parse(self.pcb.read_text())
        self.assertEqual(canonical(before.child('segment')),canonical(after.child('segment')))
        self.assertEqual(self.diff()['status'],'up_to_date')
    def test_rotation_keeps_local_pad_coordinates(self):
        self.fusion.state['occurrences'][0]['yaw_deg']=90
        core.push_fusion_to_kicad(self.pcb)
        f=parse(self.pcb.read_text()).children('footprint')[0]
        self.assertEqual(f.children('pad')[1].get('at'),['1','0','90'])
        self.assertEqual(self.diff()['status'],'up_to_date')
    def test_conflict_blocks_without_writing(self):
        self.pcb.write_text(board(x1=15));self.move_fusion();before=self.pcb.read_bytes()
        self.assertEqual(self.diff()['status'],'conflict')
        self.assertFalse(core.push_fusion_to_kicad(self.pcb)['ok']);self.assertEqual(before,self.pcb.read_bytes())
        self.assertFalse(core.update_from_kicad(self.pcb)['ok'])
    def test_explicit_keep_kicad(self):
        self.pcb.write_text(board(x1=15));self.move_fusion()
        self.assertTrue(core.update_from_kicad(self.pcb,resolution='kicad')['ok']);self.assertEqual(self.diff()['status'],'up_to_date')
    def test_explicit_keep_fusion(self):
        self.pcb.write_text(board(x1=15));self.move_fusion()
        self.assertTrue(core.push_fusion_to_kicad(self.pcb,resolution='fusion')['ok'])
        self.assertEqual(model.parse_footprints(self.pcb.read_text())[0]['x_mm'],12)
    def test_independent_edits_preserve_unreceived_baseline(self):
        self.pcb.write_text(board(x2=35));self.move_fusion()
        core.push_fusion_to_kicad(self.pcb,refs=['J1'])
        self.assertEqual([i['ref'] for i in self.diff()['incoming']],['J2'])
        self.assertEqual(model.parse_footprints(self.pcb.read_text())[1]['x_mm'],35)
    def test_selective_receive(self):
        self.pcb.write_text(board(x1=15,x2=35));core.update_from_kicad(self.pcb,refs=['J1'])
        self.assertEqual([i['ref'] for i in self.diff()['incoming']],['J2'])
    def test_selective_send(self):
        self.move_fusion();self.move_fusion(1,35);core.push_fusion_to_kicad(self.pcb,refs=['J1'])
        self.assertEqual([i['ref'] for i in self.diff()['moved_components']],['J2'])
    def test_no_component_selection_does_not_send_all(self):
        self.move_fusion();res=core.push_fusion_to_kicad(self.pcb,refs=['__none__'],include_outline=False)
        self.assertFalse(res['pushed'])
    def test_stale_preview_blocks(self):
        old=core.sha256_file(self.pcb);self.pcb.write_text(board(x2=35));self.move_fusion()
        self.assertFalse(core.push_fusion_to_kicad(self.pcb,expected_sha=old)['ok'])
    def test_atomic_write_rejects_concurrent_edit(self):
        old=core.sha256_file(self.pcb);self.pcb.write_text(board(x1=99))
        with self.assertRaises(RuntimeError): core._atomic_write(self.pcb,board(),old)
        self.assertIn('(at 99 20',self.pcb.read_text())
    def test_locked_parts_block(self):
        self.pcb.write_text(board().replace('(at 10 20 0)','(locked yes) (at 10 20 0)',1));core.link_fusion_pcb(self.pcb)
        self.move_fusion();self.assertFalse(core.push_fusion_to_kicad(self.pcb)['ok'])
    def test_z_moves_unsupported(self):
        self.fusion.state['occurrences'][0]['z_mm']=5
        self.assertTrue(self.diff()['unsupported'])
    def test_geometry_change_requires_rebuild(self):
        self.pcb.write_text(board().replace('test.step','new.step'))
        self.assertFalse(core.update_from_kicad(self.pcb)['ok'])
        self.assertTrue(core.update_from_kicad(self.pcb,dry_run=True)['requires_geometry_rebuild'])
    def test_added_and_removed_components_reported(self):
        self.pcb.write_text(board().replace(footprint(UID2,'J2',30),''))
        self.assertEqual(self.diff()['incoming'][0]['kind'],'removed')
    def test_rollback_keeps_recovery_and_fusion_baseline(self):
        original=self.pcb.read_bytes();self.move_fusion();core.push_fusion_to_kicad(self.pcb)
        res=core.rollback_kicad_pcb(self.pcb)
        self.assertEqual(original,self.pcb.read_bytes());self.assertTrue(Path(res['recovery_snapshot']).exists())
        self.assertEqual(self.diff()['status'],'kicad_changed')
    def test_failed_export_never_uses_stale_step(self):
        stale=core.get_sync_dir_for_pcb(self.pcb)/'Test.step';stale.write_text('old STEP')
        with patch.object(core,'find_kicad_cli',return_value='fake'),patch.object(core.subprocess,'run',return_value=subprocess.CompletedProcess([],1,'','export failed')):
            with self.assertRaisesRegex(RuntimeError,'export failed'): core.export_kicad_pcb(self.pcb)
        self.assertEqual(stale.read_text(),'old STEP')
    def test_export_reports_components_without_3d_model(self):
        # KiCad 10 ships .step only, so a board that still names ${KICAD9_3DMODEL_DIR}/....wrl exports
        # without those bodies (exit code 0); the import must say so instead of linking nothing silently.
        def fake_run(cmd,**kw):
            Path(cmd[cmd.index('--output')+1]).write_text('STEP')
            out='Could not add 3D model for J2.\nFile not found: ${KICAD9_3DMODEL_DIR}/x.wrl\n' if cmd[3]=='step' else ''
            return subprocess.CompletedProcess(cmd,0,out,'')
        with patch.object(core,'find_kicad_cli',return_value='fake'),patch.object(core.subprocess,'run',side_effect=fake_run) as run:
            res=core.export_kicad_pcb(self.pcb,force=True)
            self.assertEqual(res['missing_models'],['J2'])
            self.assertIn('J2',res['warning'])
            calls=run.call_count
            again=core.export_kicad_pcb(self.pcb)  # cached: kicad-cli not run again, warning kept
            self.assertEqual(run.call_count,calls)
            self.assertEqual(again['missing_models'],['J2'])
    def test_export_only_cli_parses(self):
        a=cli.build_parser().parse_args(['import',str(self.pcb),'--no-open']);self.assertTrue(a.no_open)
    def test_push_cli_contract(self):
        self.move_fusion()
        with patch.object(cli,'_print_result'):
            self.assertEqual(cli.main(['push',str(self.pcb),'--dry-run']),0)
    def test_ambiguous_directory_rejected(self):
        (self.pcb.parent/'Other.kicad_pcb').write_text(board())
        with self.assertRaisesRegex(ValueError,'Multiple'): core.resolve_pcb_path(self.pcb.parent)
    def test_missing_baseline_does_not_create_one(self):
        core._link_path(self.pcb).unlink()
        with self.assertRaises(ValueError): self.diff()
    def test_parser_ignores_parentheses_inside_strings(self):
        self.assertEqual(len(model.parse_footprints(self.pcb.read_text())),2)
    def test_outline_same_bbox_shape_change_detected(self):
        self.fusion.state['pcb_outline']['primitives'][0]['end_mm']=[49,0]
        self.assertTrue(self.diff()['outline_changed'])
        with self.assertRaises(ValueError): core.push_fusion_to_kicad(self.pcb)
    def test_closed_outline_push_preserves_copper(self):
        for edge in self.fusion.state['pcb_outline']['primitives']:
            for key in ('start_mm','end_mm'):
                edge[key]=[edge[key][0]+1,edge[key][1]]
        before=canonical(parse(self.pcb.read_text()).child('segment'))
        result=core.push_fusion_to_kicad(self.pcb,include_components=False)
        self.assertTrue(result['outline_updated'])
        self.assertEqual(before,canonical(parse(self.pcb.read_text()).child('segment')))
        self.assertEqual(self.diff()['status'],'up_to_date')
    def test_structural_conflict_cannot_be_forced_into_old_model(self):
        self.pcb.write_text(board().replace('test.step','new.step'));self.move_fusion()
        self.assertFalse(core.push_fusion_to_kicad(self.pcb,resolution='fusion')['ok'])
    def test_rebuild_blocked_by_pending_fusion_placements(self):
        self.pcb.write_text(board().replace('test.step','new.step'));self.move_fusion(1,35)
        self.assertFalse(core.update_from_kicad(self.pcb,replace_geometry=True)['ok'])
    def test_corrupt_snapshot_rejected(self):
        self.move_fusion();result=core.push_fusion_to_kicad(self.pcb)
        Path(result['snapshot_file']).write_text('corrupt')
        before=self.pcb.read_bytes()
        with self.assertRaises(ValueError):core.rollback_kicad_pcb(self.pcb)
        self.assertEqual(before,self.pcb.read_bytes())
    def change_outline(self):
        edges=model.parse_edges(self.pcb.read_text())['edge_primitives']
        for edge in edges:
            for key in ('start_mm','end_mm'):
                if edge[key][0]==50:edge[key][0]=51
        self.pcb.write_text(model.replace_edges(self.pcb.read_text(),edges))
        return dict(board_name='Test',pcb_file=str(self.pcb),pcb_sha256=core.sha256_file(self.pcb),
                    board_step_file='/tmp/staged.step',interface=core.extract_pcb_mechanical_interface(self.pcb))
    def test_outline_receive_updates_substrate_without_rebuilding_components(self):
        exported=self.change_outline();before=copy.deepcopy(self.fusion.state['occurrences'])
        with patch.object(core,'export_board_substrate',return_value=exported):
            result=core.update_from_kicad(self.pcb)
        self.assertTrue(result['outline_updated']);self.assertEqual(before,self.fusion.state['occurrences'])
        self.assertEqual(self.diff()['status'],'up_to_date')
        self.assertNotIn('replace_board_geometry',[a for a,_ in self.fusion.calls])
    def test_outline_receive_retains_independent_fusion_move(self):
        exported=self.change_outline();self.move_fusion(1,35)
        result=core.update_from_kicad(self.pcb,refs=['Board outline'],prepared_outline=exported)
        self.assertTrue(result['ok']);self.assertEqual(self.fusion.state['occurrences'][1]['kx_mm'],35)
        self.assertEqual([i['ref'] for i in self.diff()['moved_components']],['J2'])
    def test_outline_receive_failed_import_does_not_acknowledge_baseline(self):
        exported=self.change_outline();before=core._link_path(self.pcb).read_bytes()
        real=self.fusion
        def bridge(action,payload=None,**kw):
            if action=='update_board_outline':return dict(ok=False,error='Import failed')
            return real(action,payload,**kw)
        with patch.object(core,'call_fusion_bridge',bridge):
            self.assertFalse(core.update_from_kicad(self.pcb,prepared_outline=exported)['ok'])
        self.assertEqual(before,core._link_path(self.pcb).read_bytes())
    def test_outline_receive_rejects_stale_prepared_export(self):
        exported=self.change_outline();exported['pcb_sha256']='stale'
        self.assertFalse(core.update_from_kicad(self.pcb,prepared_outline=exported)['ok'])
    def test_outline_is_receivable_in_normal_dry_run(self):
        self.change_outline();result=core.update_from_kicad(self.pcb,dry_run=True)
        self.assertTrue(result['requires_outline_update']);self.assertFalse(result['requires_geometry_rebuild'])
    def test_invalid_sexpr_rejected(self):
        with self.assertRaises(ValueError): parse('(kicad_pcb (bad "unterminated)')
    def test_dry_run_never_writes(self):
        self.move_fusion();before=self.pcb.read_bytes();core.push_fusion_to_kicad(self.pcb,dry_run=True)
        self.assertEqual(before,self.pcb.read_bytes());self.assertFalse((self.pcb.parent/'.fusion-sync/snapshots').exists())
    def test_silkscreen_and_board_layers_ignored_during_component_matching(self):
        self.fusion.state['occurrences'].append(dict(
            name='Test_silkscreen:1',component_name='Test_silkscreen',kicad_uuid='',
            kicad_ref='',kx_mm=0,ky_mm=0,z_mm=1.6,yaw_deg=0,is_flipped_z=False,
            is_pcb_substrate=False,is_board_layer=True
        ))
        self.assertEqual(self.diff()['status'],'up_to_date')
    def test_import_and_update_cli_accept_silkscreen_flags(self):
        a=cli.build_parser().parse_args(['import',str(self.pcb),'--include-silkscreen','--include-pads','--include-soldermask'])
        self.assertTrue(a.include_silkscreen);self.assertTrue(a.include_pads);self.assertTrue(a.include_soldermask)
        b=cli.build_parser().parse_args(['update',str(self.pcb),'--replace-geometry','--include-silkscreen'])
        self.assertTrue(b.include_silkscreen)
    def test_board_layer_toggle_updates_in_place_without_file_changes(self):
        self.fusion.state['board_layers']=dict(include_silkscreen=True,include_pads=False,include_soldermask=True)
        d=core.diff_fusion_to_kicad(self.pcb,desired_layers=dict(include_silkscreen=True,include_pads=False,include_soldermask=False))
        self.assertEqual(d['status'],'kicad_changed')
        self.assertEqual([i['kind'] for i in d['incoming']],['board_layers'])
        exported=dict(board_name='Test',pcb_file=str(self.pcb),pcb_sha256=core.sha256_file(self.pcb),
                      board_step_file='/tmp/staged.step',interface=core.extract_pcb_mechanical_interface(self.pcb),
                      export_opts=dict(include_silkscreen=True,include_pads=False,include_soldermask=False))
        res=core.update_from_kicad(self.pcb,refs=['3D board layers'],prepared_outline=exported)
        self.assertTrue(res['ok']);self.assertTrue(res['outline_updated'])
        self.assertEqual(self.fusion.state['board_layers']['include_soldermask'],False)
        d2=core.diff_fusion_to_kicad(self.pcb,desired_layers=dict(include_silkscreen=True,include_pads=False,include_soldermask=False))
        self.assertEqual(d2['status'],'up_to_date')

if __name__=='__main__': unittest.main()

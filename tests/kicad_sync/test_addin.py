"""Exercise the Fusion adapter contract with minimal SDK doubles; no live document is touched."""
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock,patch

from kicad_fusion_sync import core


class Attributes:
    def __init__(self): self.data={}
    def add(self,g,k,v):
        item=types.SimpleNamespace(value=v)
        item.deleteMe=lambda:self.data.pop((g,k),None)
        self.data[g,k]=item
    def itemByName(self,g,k): return self.data.get((g,k))


class Matrix:
    def __init__(self): self.data=[[float(i==j) for j in range(4)] for i in range(4)]
    @classmethod
    def create(cls): return cls()
    def copy(self):
        x=Matrix();x.data=[r[:] for r in self.data];return x
    def getCell(self,i,j):return self.data[i][j]
    def setCell(self,i,j,v):self.data[i][j]=v
    def invert(self):
        for i in range(3):self.data[i][3]=-self.data[i][3]
        return True
    def setToRotation(self,*args): pass
    @property
    def translation(self): return None
    @translation.setter
    def translation(self,v):
        for i in range(3):self.data[i][3]=v[i]


class Items(list):
    @property
    def count(self): return len(self)
    def item(self,i):return self[i]


class Occurrence:
    def __init__(self,parent,name,transform=None):
        self.nativeObject=None;self.parent=parent;self.name=name;self.fullPathName=name;self.attributes=Attributes()
        self.transform2=transform or Matrix();self.childOccurrences=Items();self.isGrounded=False;self.isLightBulbOn=True
        self.isGroundToParent=False;self.assemblyContext=None
        self.component=types.SimpleNamespace(name=name,bRepBodies=Items(),sketches=Items())
    def deleteMe(self): self.parent.remove(self)


class Occurrences(Items):
    def addNewComponent(self,transform):
        o=Occurrence(self,'new',transform);self.append(o);return o


class AdapterTests(unittest.TestCase):
    def setUp(self):
        handlers=('CommandCreatedEventHandler','CommandEventHandler','CustomEventHandler','HTMLEventHandler','ApplicationCommandEventHandler')
        sdk=types.ModuleType('adsk'); c=types.ModuleType('adsk.core'); f=types.ModuleType('adsk.fusion')
        for n in handlers:setattr(c,n,object)
        c.Matrix3D=Matrix;c.Point3D=types.SimpleNamespace(create=lambda *v:v);c.Vector3D=c.Point3D
        f.Sketch=object;f.Design=types.SimpleNamespace(cast=lambda x:x)
        f.DesignIntentTypes=types.SimpleNamespace(PartDesignIntentType=1,HybridDesignIntentType=3)
        c.UserInterfaceThemes=types.SimpleNamespace(ClassicUserInterfaceTheme=0,LightGrayUserInterfaceTheme=1,DarkBlueUserInterfaceTheme=2,DarkGrayUserInterfaceTheme=3)
        sdk.core=c;sdk.fusion=f
        mods=patch.dict(sys.modules,{'adsk':sdk,'adsk.core':c,'adsk.fusion':f});mods.start();self.addCleanup(mods.stop)
        file=Path(__file__).parents[2]/'addins/KiCadFusionSync/KiCadFusionSync.py'
        spec=importlib.util.spec_from_file_location('adapter_under_test',file);self.a=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.a)
        root=types.SimpleNamespace(occurrences=Occurrences(),attributes=Attributes())
        self.design=types.SimpleNamespace(rootComponent=root,designIntent=1)
        self.a._app=types.SimpleNamespace(activeProduct=self.design,importManager=Mock(),activeDocument=types.SimpleNamespace(name='Test'))
        self.a._app.importManager.importToTarget.return_value=True
        self.a._ui=types.SimpleNamespace(activeCommand='SelectCommand')
        self.a._core=lambda:core
        self.a._create_interface_sketch=Mock(return_value={'ok':True})
        self.payload=dict(board_name='Board',pcb_file='/tmp/Board.kicad_pcb',step_file='/tmp/Board.step',interface={})
    def test_attributes_are_read_and_cleared_in_the_sync_group_only(self):
        entity=types.SimpleNamespace(attributes=Attributes())
        entity.attributes.add('SomeOtherAddIn','kicad_uuid','foreign')
        self.assertIsNone(self.a._attr(entity,'kicad_uuid'))
        entity.attributes.add(self.a.ATTR_GROUP,'kicad_uuid','new')
        self.assertEqual(self.a._attr(entity,'kicad_uuid').value,'new')
        self.a._del_attr(entity,'kicad_uuid')
        self.assertIsNone(self.a._attr(entity,'kicad_uuid'))
        self.assertIsNotNone(entity.attributes.itemByName('SomeOtherAddIn','kicad_uuid'))
    def test_part_document_converts_to_hybrid_before_import(self):
        r=self.a._import_board(self.payload)
        self.assertTrue(r['ok']);self.assertEqual(self.design.designIntent,3)
        self.assertEqual(len(self.design.rootComponent.occurrences),1)
    def test_import_tells_the_user_about_components_without_3d_model(self):
        pcb=Path(tempfile.mkdtemp())/'Board.kicad_pcb';pcb.write_text('(kicad_pcb)')
        payload=dict(self.payload,pcb_file=str(pcb),pcb_sha256=core.sha256_file(pcb),mode='import',
                     document=self.a._app.activeDocument,missing_models=['J1'],warning='KiCad found no 3D model for J1')
        self.a._ui.messageBox=Mock();self.a._refresh=Mock(return_value={'ok':True})
        self.a._core_call=Mock(return_value=dict(ok=True,moved_components=[],outline_changed=False,unsupported=[],conflicts=[]))
        self.a._finish_export(payload)
        self.a._ui.messageBox.assert_called_once()
        self.assertIn('J1',self.a._ui.messageBox.call_args.args[0])
        self.a._ui.messageBox.reset_mock();payload.pop('warning');self.a._import_board=Mock(return_value={'ok':True})
        self.a._finish_export(dict(payload,mode='rebuild'))
        self.a._ui.messageBox.assert_not_called()
    def test_board_body_outline_ignores_drilled_holes(self):
        # Pin, via and NPTH holes in the board body are not Edge.Cuts. Only a hole KiCad also has as an
        # Edge.Cuts circle belongs to the outline, wherever the footprints are now (a received move does
        # not re-cut the body); otherwise a later Send writes one Edge.Cuts circle per THT pin.
        c=sys.modules['adsk.core']; ns=types.SimpleNamespace
        c.SurfaceTypes=ns(PlaneSurfaceType='plane'); c.Curve3DTypes=ns(Circle3DCurveType='circle',Line3DCurveType='line',Arc3DCurveType='arc')
        c.Plane=ns(cast=lambda g:g); c.Circle3D=ns(cast=lambda g:g); c.Arc3D=ns(cast=lambda g:g)
        class P:
            def __init__(self,x,y): self.x,self.y=x,y
            def copy(self): return P(self.x,self.y)
        def line(a,b): return ns(edge=ns(geometry=ns(curveType='line'),startVertex=ns(geometry=P(*a)),endVertex=ns(geometry=P(*b))))
        def hole(x,y,r): return ns(isOuter=False,coEdges=[ns(edge=ns(geometry=ns(curveType='circle',center=P(x,y),radius=r)))])
        outer=ns(isOuter=True,coEdges=[line((0,0),(5,0)),line((5,0),(5,-4)),line((5,-4),(0,-4)),line((0,-4),(0,0))])
        # cm in Fusion, y flipped: (1,-1) r=.05 -> KiCad (10,10) r=0.5 mm; (3,-2) r=.15 -> (30,20) r=1.5 mm
        face=ns(geometry=ns(surfaceType='plane',normal=ns(z=1.0,copy=lambda:ns(z=1.0))),area=20,
                loops=[outer,hole(1,-1,.05),hole(3,-2,.15)])
        body=ns(faces=[face])
        edge_circle=dict(type='gr_circle',center_mm=[30,20],radius_mm=1.5)
        res=self.a._extract_face_loops_and_holes(body,None,[edge_circle])
        circles=[p for p in res['primitives'] if p['type']=='gr_circle']
        self.assertEqual([(p['center_mm'],round(p['radius_mm'],3)) for p in circles],[([30.0,20.0],1.5)])
        self.assertEqual(len([p for p in res['primitives'] if p['type']=='gr_line']),4)
        self.assertEqual(len(res['holes']),2)
    def test_board_body_outline_ignores_drilled_slots(self):
        # Oval pad holes (USB-C shield tabs and the like) are cut into the body as stadium loops. They
        # are drills too, unless KiCad has the same slot on Edge.Cuts. A cutout of any other shape
        # drawn in Fusion still counts as outline.
        c=sys.modules['adsk.core']; ns=types.SimpleNamespace
        c.SurfaceTypes=ns(PlaneSurfaceType='plane'); c.Curve3DTypes=ns(Circle3DCurveType='circle',Line3DCurveType='line',Arc3DCurveType='arc')
        c.Plane=ns(cast=lambda g:g); c.Circle3D=ns(cast=lambda g:g); c.Arc3D=ns(cast=lambda g:g)
        class P:
            def __init__(self,x,y): self.x,self.y=x,y
            def copy(self): return P(self.x,self.y)
        def line(a,b): return ns(edge=ns(geometry=ns(curveType='line'),startVertex=ns(geometry=P(*a)),endVertex=ns(geometry=P(*b))))
        def arc(a,centre,b,r,mid):
            ev=ns(getParameterExtents=lambda:(True,0,1),getPointAtParameter=lambda t:(True,P(*mid)))
            return ns(edge=ns(geometry=ns(curveType='arc',center=P(*centre),radius=r),evaluator=ev,
                              startVertex=ns(geometry=P(*a)),endVertex=ns(geometry=P(*b))))
        def slot(x0,x1,y,r):
            return ns(isOuter=False,coEdges=[line((x0,y+r),(x1,y+r)),arc((x1,y+r),(x1,y),(x1,y-r),r,(x1+r,y)),
                                             line((x1,y-r),(x0,y-r)),arc((x0,y-r),(x0,y),(x0,y+r),r,(x0-r,y))])
        outer=ns(isOuter=True,coEdges=[line((0,0),(5,0)),line((5,0),(5,-4)),line((5,-4),(0,-4)),line((0,-4),(0,0))])
        cutout=ns(isOuter=False,coEdges=[line((1,-3),(1.5,-3)),line((1.5,-3),(1.5,-3.5)),line((1.5,-3.5),(1,-3.5)),line((1,-3.5),(1,-3))])
        face=ns(geometry=ns(surfaceType='plane',normal=ns(z=1.0,copy=lambda:ns(z=1.0))),area=20,
                loops=[outer,slot(2,2.2,-1,.05),slot(3.5,3.8,-3,.1),cutout])
        # KiCad mm: the second slot runs (35,30)-(38,30), 2 mm wide, and is drawn on Edge.Cuts.
        kicad=[dict(type='gr_line',start_mm=[35,29],end_mm=[38,29]),dict(type='gr_arc',start_mm=[38,29],mid_mm=[39,30],end_mm=[38,31]),
               dict(type='gr_line',start_mm=[38,31],end_mm=[35,31]),dict(type='gr_arc',start_mm=[35,31],mid_mm=[34,30],end_mm=[35,29])]
        res=self.a._extract_face_loops_and_holes(ns(faces=[face]),None,kicad)
        lines=[p for p in res['primitives'] if p['type']=='gr_line']; arcs=[p for p in res['primitives'] if p['type']=='gr_arc']
        self.assertEqual(len(lines),4+2+4)
        self.assertEqual(sorted(tuple(a['mid_mm']) for a in arcs),[(34.0,30.0),(39.0,30.0)])
        self.assertFalse(any(20<=q[0]<=22.5 and 9<=q[1]<=11 for p in res['primitives'] for q in p['points_mm']))
    def test_duplicate_import_rejected(self):
        self.a._import_board(self.payload)
        with self.assertRaisesRegex(ValueError,'already imported'):self.a._import_board(self.payload)
        self.assertEqual(len(self.design.rootComponent.occurrences),1)
    def test_failed_import_removes_staging_container(self):
        self.a._app.importManager.importToTarget.return_value=False
        with self.assertRaises(RuntimeError):self.a._import_board(self.payload)
        self.assertEqual(len(self.design.rootComponent.occurrences),0)
    def test_rebuild_retains_previous_container_and_transform(self):
        self.a._import_board(self.payload);old=self.design.rootComponent.occurrences[0]
        old.transform2.setCell(0,3,12)
        self.a._import_board(self.payload,replace=True)
        self.assertFalse(old.isLightBulbOn)
        self.assertIsNotNone(old.attributes.itemByName('KiCadSync','sync_history'))
        current=self.a._find_pcb_container_occurrence(self.design.rootComponent,'Board')
        self.assertEqual(current.transform2.getCell(0,3),12)
    def test_failed_rebuild_preserves_active_old_geometry(self):
        self.a._import_board(self.payload);old=self.design.rootComponent.occurrences[0]
        self.a._create_interface_sketch.side_effect=RuntimeError('sketch failed')
        with self.assertRaises(RuntimeError):self.a._import_board(self.payload,replace=True)
        self.assertTrue(old.isLightBulbOn);self.assertFalse(old.attributes.itemByName('KiCadSync','sync_history'))
        self.assertEqual(len(self.design.rootComponent.occurrences),1)
    def test_rebuild_deferred_during_active_command(self):
        self.a._import_board(self.payload);self.a._ui.activeCommand='MoveCommand'
        with self.assertRaisesRegex(ValueError,'Finish'):self.a._import_board(self.payload,replace=True)
    def test_watcher_waits_for_stable_save_and_notifies_once(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'Board.kicad_pcb';p.write_text('saved version')
            self.a._get_active_pcb_info=lambda:{'pcb_file':str(p)}
            data={'ok':True,'incoming':[{'ref':'J1'}]}
            def refresh(visible=False):
                self.a._last_watch_signature=(str(p),core.sha256_file(p));return data
            self.a._refresh=refresh;self.a._publish=Mock()
            self.a._poll_changes();self.a._publish.assert_not_called()
            self.a._poll_changes();self.a._publish.assert_called_once_with(data,True)
            self.a._poll_changes();self.a._publish.assert_called_once()
    def test_watcher_does_not_interrupt_active_command(self):
        self.a._ui.activeCommand='SketchCommand';self.a._get_active_pcb_info=Mock()
        self.a._poll_changes();self.a._get_active_pcb_info.assert_not_called()
    def test_inprocess_core_restores_bridge_on_failure(self):
        original=core.call_fusion_bridge
        with self.assertRaises(AttributeError):self.a._core_call('unknown_function')
        self.assertIs(core.call_fusion_bridge,original)
    def test_substrate_detection_handles_fusion_duplicate_name_suffix(self):
        o=Occurrence([], 'default_PCB (2)')
        self.assertTrue(self.a._is_substrate(o))
        o.component.name='ConnectorPCB'
        self.assertFalse(self.a._is_substrate(o))
    def test_pending_positions_are_captured_before_feature_recompute(self):
        self.design.snapshots=Mock(hasPendingSnapshot=True)
        self.a._capture_pending_positions(self.design)
        self.design.snapshots.add.assert_called_once()
    def test_no_position_snapshot_added_when_nothing_moved(self):
        self.design.snapshots=Mock(hasPendingSnapshot=False)
        self.a._capture_pending_positions(self.design)
        self.design.snapshots.add.assert_not_called()
    def _receive_setup(self):
        root=self.design.rootComponent
        container=Occurrence(root.occurrences,'Board_PCBA');root.occurrences.append(container)
        container.attributes.add('KiCadSync','kicad_board_name','Board')
        part=Occurrence(container.childOccurrences,'C2');container.childOccurrences.append(part)
        part.component.bRepBodies=Items([object()]);part.attributes.add('KiCadSync','kicad_uuid','c2')
        part.transform2.setCell(0,3,.5)
        self.a._extract_pcb_state=lambda payload:{'occurrences':[dict(kicad_uuid='c2',kx_mm=part.transform2.getCell(0,3)*10,ky_mm=0,yaw_deg=0)]}
        return part
    def test_received_placement_is_captured_after_it_is_applied(self):
        # Live Fusion: an uncaptured position is dropped by the next Move, so P3 snapped back.
        part=self._receive_setup()
        seen=[]
        self.design.snapshots=Mock(hasPendingSnapshot=True)
        self.design.snapshots.add.side_effect=lambda:seen.append(part.transform2.getCell(0,3))
        result=self.a._apply_placements(dict(board_name='Board',changes=[dict(uuid='c2',ref='C2',kx_mm=20,ky_mm=0,yaw_deg=0)]))
        self.assertTrue(result['ok']);self.assertEqual(part.transform2.getCell(0,3),2)
        self.assertEqual(seen,[2])  # captured once, with the received pose, never before applying
    def test_receive_rolls_back_if_capturing_moves_the_part(self):
        part=self._receive_setup()
        self.design.snapshots=Mock(hasPendingSnapshot=True)
        self.design.snapshots.add.side_effect=lambda:part.transform2.setCell(0,3,1)
        with self.assertRaisesRegex(RuntimeError,'C2'):
            self.a._apply_placements(dict(board_name='Board',changes=[dict(uuid='c2',ref='C2',kx_mm=20,ky_mm=0,yaw_deg=0)]))
        self.assertEqual(part.transform2.getCell(0,3),.5)
    def _imported_footprint(self, container, name, uuid):
        # STEP import: footprint occurrence -> body occurrence that is Ground to Parent and carries the link.
        outer=Occurrence(container.childOccurrences,name);outer.fullPathName='Board_PCBA:1+'+name
        outer.assemblyContext=container;container.childOccurrences.append(outer)
        inner=Occurrence(outer.childOccurrences,name+'_body');inner.fullPathName=outer.fullPathName+'+'+name+'_body'
        inner.isGroundToParent=True;inner.assemblyContext=outer;outer.childOccurrences.append(inner)
        inner.component.bRepBodies=Items([object()]);inner.attributes.add('KiCadSync','kicad_uuid',uuid)
        return outer,inner
    def test_receive_moves_the_parent_of_a_ground_to_parent_part(self):
        # Live Fusion: a pose set on the Ground-to-Parent body occurrence is dropped on capture/recompute.
        root=self.design.rootComponent
        container=Occurrence(root.occurrences,'Board_PCBA');container.fullPathName='Board_PCBA:1';root.occurrences.append(container)
        container.attributes.add('KiCadSync','kicad_board_name','Board')
        outer,inner=self._imported_footprint(container,'P3','p3')
        outer.transform2.setCell(0,3,.5);inner.transform2.setCell(0,3,.5)
        self.a._extract_pcb_state=lambda payload:{'occurrences':[dict(kicad_uuid='p3',kx_mm=outer.transform2.getCell(0,3)*10,ky_mm=0,yaw_deg=0)]}
        seen=[]
        self.design.snapshots=Mock(hasPendingSnapshot=True)
        self.design.snapshots.add.side_effect=lambda:seen.append(outer.transform2.getCell(0,3))
        result=self.a._apply_placements(dict(board_name='Board',changes=[dict(uuid='p3',ref='P3',kx_mm=20,ky_mm=0,yaw_deg=0)]))
        self.assertTrue(result['ok'])
        self.assertEqual(outer.transform2.getCell(0,3),2);self.assertEqual(inner.transform2.getCell(0,3),.5)
        self.assertEqual(seen,[2])
    def test_receive_refuses_to_move_a_parent_shared_with_other_parts(self):
        root=self.design.rootComponent
        container=Occurrence(root.occurrences,'Board_PCBA');container.fullPathName='Board_PCBA:1';root.occurrences.append(container)
        container.attributes.add('KiCadSync','kicad_board_name','Board')
        outer,inner=self._imported_footprint(container,'P3','p3')
        _,other=self._imported_footprint(container,'P1','p1')
        outer.isGroundToParent=True  # climbing further would reach the board container
        self.design.snapshots=Mock(hasPendingSnapshot=False)
        with self.assertRaisesRegex(ValueError,'P3.*Ground to Parent'):
            self.a._apply_placements(dict(board_name='Board',changes=[dict(uuid='p3',ref='P3',kx_mm=20,ky_mm=0,yaw_deg=0)]))
        self.assertEqual(outer.transform2.getCell(0,3),0)
    def test_import_into_linked_document_is_refused_before_exporting(self):
        self.a._get_active_pcb_info=lambda:{'pcb_file':'/boards/Board.kicad_pcb'}
        self.a._ui.createFileDialog=Mock();self.a._start_export=Mock()
        with self.assertRaisesRegex(ValueError,'already holds Board.kicad_pcb'):self.a._run_action('import')
        self.a._ui.createFileDialog.assert_not_called();self.a._start_export.assert_not_called()
    def test_panel_follows_switch_to_unlinked_document(self):
        self.a._palette_data={'ok':True,'status':'kicad_changed','pcb_file':'/boards/Other.kicad_pcb'}
        self.a._publish=Mock();self.a._poll_changes()
        self.assertEqual(self.a._publish.call_args[0][0]['status'],'unlinked')
    def test_missing_pcb_offers_relocation_instead_of_an_error(self):
        self.a._get_active_pcb_info=lambda:{'pcb_file':'/gone/Board.kicad_pcb'}
        self.a._publish=Mock();self.a._poll_changes()
        self.assertEqual(self.a._publish.call_args[0][0]['status'],'pcb_file_not_found')
        self.a._publish.reset_mock();self.a._run_action('push',{})
        self.assertEqual(self.a._publish.call_args[0][0]['status'],'pcb_file_not_found')
    def test_relocate_repoints_document_and_rejects_other_boards(self):
        import adsk.core
        adsk.core.DialogResults=types.SimpleNamespace(DialogOK=0)
        root=self.design.rootComponent
        with tempfile.TemporaryDirectory() as td:
            new=(Path(td)/'Board.kicad_pcb').resolve();new.write_text('x')
            other=(Path(td)/'Other.kicad_pcb').resolve();other.write_text('x')
            self.a._import_board(dict(self.payload,pcb_file='/old/Board.kicad_pcb'))
            part=Occurrence([],'J1');part.component.bRepBodies.append(object());part.attributes.add('KiCadSync','kicad_uuid','u1')
            root.occurrences[0].childOccurrences.append(part)
            pick=lambda f:setattr(self.a._ui,'createFileDialog',lambda:types.SimpleNamespace(showOpen=lambda:0,filename=str(f)))
            pick(other)
            with self.assertRaisesRegex(ValueError,'linked to Board.kicad_pcb'):self.a._relocate()
            pick(new)
            with patch.object(core,'_read_link',side_effect=ValueError('none')):
                with self.assertRaisesRegex(ValueError,'.fusion-sync'):self.a._relocate()
            with patch.object(core,'_read_link',return_value={'kicad':{'footprints':{'zzz':{}}}}):
                with self.assertRaisesRegex(ValueError,'different board'):self.a._relocate()
            self.assertEqual(self.a._get_active_pcb_info()['pcb_file'],'/old/Board.kicad_pcb')
            with patch.object(core,'_read_link',return_value={'kicad':{'footprints':{'u1':{}}}}):
                self.assertEqual(self.a._relocate(),str(new))
            self.assertEqual(self.a._get_active_pcb_info()['pcb_file'],str(new))
            self.assertEqual(root.occurrences[0].attributes.itemByName('KiCadSync','kicad_pcb_path').value,str(new))
    def test_missing_geometry_does_not_guess_another_container(self):
        self.assertIsNone(self.a._find_pcb_container_occurrence(self.design.rootComponent,'Missing'))
    def test_board_layer_detection_separates_silkscreen_from_substrate(self):
        silk=Occurrence([],'default_silkscreen (1)')
        self.assertFalse(self.a._is_substrate(silk))
        self.assertTrue(self.a._is_board_layer(silk))
        sub=Occurrence([],'default_PCB (1)')
        self.assertTrue(self.a._is_substrate(sub))
        self.assertFalse(self.a._is_board_layer(sub))
    def test_theme_changes_reach_the_open_panel(self):
        themes=sys.modules['adsk.core'].UserInterfaceThemes
        palette=Mock(isVisible=True)
        self.a._ui=types.SimpleNamespace(palettes=types.SimpleNamespace(itemById=lambda i:palette))
        prefs=types.SimpleNamespace(activeUserInterfaceTheme=themes.DarkBlueUserInterfaceTheme)
        self.a._app.preferences=types.SimpleNamespace(generalPreferences=prefs)
        self.a._CommandTerminated().notify(None)  # e.g. the Preferences dialog closed
        palette.sendInfoToHTML.assert_called_once_with('theme','darkblue')
        self.assertEqual(self.a._execute_on_main_thread(dict(command='theme')),dict(ok=True,theme='darkblue',panel_open=True))
        palette.sendInfoToHTML.assert_called_once()  # unchanged: nothing sent again
        prefs.activeUserInterfaceTheme=themes.DarkGrayUserInterfaceTheme
        self.a._execute_on_main_thread(dict(command='theme'))
        palette.sendInfoToHTML.assert_called_with('theme','dark')
        palette.isVisible=False
        prefs.activeUserInterfaceTheme=themes.LightGrayUserInterfaceTheme
        self.assertFalse(self.a._sync_theme()['panel_open'])
        palette.sendInfoToHTML.assert_called_with('theme','dark')  # closed panel: nothing sent
    def test_watch_loop_checks_the_theme_only_while_the_panel_is_open(self):
        sent=[]
        self.a._enqueue=lambda req:sent.append(req['command'])
        waits=iter([False,False,True])
        self.a._stop_event=types.SimpleNamespace(wait=lambda s:next(waits))
        self.a._poll_pending=types.SimpleNamespace(is_set=lambda:True,set=lambda:None)
        self.a._panel_open=False
        self.a._watch_loop()
        self.assertEqual(sent,[])
        waits=iter([False,True]);self.a._stop_event=types.SimpleNamespace(wait=lambda s:next(waits))
        self.a._panel_open=True
        self.a._watch_loop()
        self.assertEqual(sent,['theme'])

if __name__=='__main__':unittest.main()

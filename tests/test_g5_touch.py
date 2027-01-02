"""Prototype tests for G5 two-pointer rear-screen touch (tmp only)."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / 'zf_qemu' / 'gui.html'


class TwoPointerTouchTests(unittest.TestCase):
    def test_two_pointer_map_and_combined_value(self):
        html = HTML.read_text(encoding='utf-8')
        self.assertIn('const touchPointers=new Map();let touchSentAt=0,touchTimer=null;', html)
        self.assertNotIn('touchPointer=null', html)
        self.assertNotIn('touchPointer!==', html)
        self.assertNotIn('touchPointer===null', html)
        self.assertIn("const touchValue=()=>[...touchPointers.values()].join('+');", html)
        self.assertIn('const showTouches=()=>{const value=touchValue();touchBadge.textContent=value;rearScreen.classList.toggle(\'touching\',touchPointers.size>0);return value};', html)
        self.assertIn("lcd.addEventListener('pointerdown',e=>{if(e.button!==0||touchPointers.size>=2||touchPointers.has(e.pointerId))return;e.preventDefault();lcd.setPointerCapture(e.pointerId);touchPointers.set(e.pointerId,touchPoint(e));showTouches();touchSentAt=performance.now();sendTouch(touchValue())});", html)
        self.assertIn("lcd.addEventListener('pointermove',e=>{if(!touchPointers.has(e.pointerId))return;touchPointers.set(e.pointerId,touchPoint(e));showTouches();scheduleTouch()});", html)
        self.assertIn('const flushTouch=()=>{touchTimer=null;touchSentAt=performance.now();sendTouch(touchValue())};', html)
        self.assertIn('const endTouch=e=>{if(e&&e.pointerId!==undefined){if(!touchPointers.has(e.pointerId))return;touchPointers.delete(e.pointerId);', html)
        self.assertIn('const value=showTouches();touchSentAt=performance.now();sendTouch(value)};', html)
        self.assertIn('if(touchPointers.size)endTouch();if(zoomPointer!==null)endZoomTouch();', html)
        self.assertIn('后屏支持双指（最多 2 触点）', html)
        self.assertIn("const sendTouch=value=>enqueueInput(()=>api('/api/control',{kind:'touch',value})).catch(showError);", html)
        self.assertIn("lcd.addEventListener('lostpointercapture',endTouch);", html)
        self.assertIn('lcd.hasPointerCapture&&lcd.hasPointerCapture(e.pointerId)', html)

    def test_single_pointer_zoom_overlay_remains(self):
        html = HTML.read_text(encoding='utf-8')
        self.assertIn('let zoomPointer=null,zoomSentAt=0,zoomTimer=null;', html)
        self.assertIn("lcdZoom.addEventListener('pointerdown',e=>{if(e.button!==0||zoomPointer!==null)return;", html)
        self.assertIn("const endZoomTouch=e=>{if(zoomPointer===null)return;", html)


if __name__ == '__main__':
    unittest.main()

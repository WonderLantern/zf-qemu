#!/usr/bin/env python3
import unittest
from pathlib import Path
from zf_qemu import gui_server

class ZoomOverlayHtmlTests(unittest.TestCase):
    def test_zoom_overlay_markup_and_handlers(self):
        html = Path(gui_server.__file__).with_name('gui.html').read_text(encoding='utf-8')
        for marker in ('id="zoom-open"', 'id="zoom-overlay"', 'id="lcd-zoom"', 'id="zoom-close"',
                       'id="zoom-status"', 'class="zoom-open"', '后屏 1:1（1024×682，可触摸）',
                       '[hidden]{display:none}', 'width:1024px;height:682px;max-width:none', '-webkit-user-drag:none', 'draggable="false"',
                       'const openZoom=', 'const closeZoom=', 'const zoomPoint=', 'const endZoomTouch=',
                       "lcdZoom.addEventListener('pointerdown'", "lcdZoom.addEventListener('pointermove'",
                       "lcdZoom.addEventListener('pointerup',endZoomTouch)",
                       "if(zoomPointer!==null)endZoomTouch();",
                       "if(id==='lcd'){const zoom=$('lcd-zoom');if(zoom)zoom.src=src}",
                       "enqueueInput(()=>api('/api/control',{kind:'touch',value}))"):
            self.assertIn(marker, html)
        self.assertIn('id="zoom-overlay" class="zoom-overlay" hidden', html)
        self.assertNotIn("lcd.addEventListener('dblclick'", html)
        self.assertNotIn('touchQueue', html)

if __name__ == '__main__':
    unittest.main(verbosity=2)

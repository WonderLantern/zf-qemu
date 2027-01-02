#!/usr/bin/env python3
import unittest
from pathlib import Path
from zf_qemu import gui_server

class FrameStatsHtmlTests(unittest.TestCase):
    def test_frame_stats_gadget(self):
        html = Path(gui_server.__file__).with_name('gui.html').read_text(encoding='utf-8')
        for marker in ('id="frame-stats"', '画面刷新统计中…', 'const updateFrameStats=(p,panel)=>',
                       'const renderFrameStats=()=>', 'updateFrameStats(p,panel);',
                       "const version=Number(p.frame_version||0);", 'lcdFrames=Number(lcd.frames)',
                       'evfFrames=Number(evf.frames)', 'frameStats.newRate=', 'frameStats.lcdRate=',
                       'frameStats.evfRate=', "parts.push('合成 '", 'const pickPanelDims=(lcd,evf)=>{',
                       'const [w,h]=pickPanelDims(lcd,evf);', '画面更新 '):
            self.assertIn(marker, html)
        self.assertNotIn('画面缓存刷新 3 FPS', html)
        self.assertNotIn('新帧 ', html)

if __name__ == '__main__':
    unittest.main(verbosity=2)

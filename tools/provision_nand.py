"""Local-only Zf ANAND provisioning using unchanged guest firmware functions.

No camera, host networking, firmware patch or guessed on-flash format.
The debug call is used only while preparing a NEW emulated NAND file.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import socket
import struct
import subprocess
import time

def identity(path):
    path = Path(path).resolve()
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return {'path': str(path), 'bytes': path.stat().st_size, 'sha256': digest.hexdigest()}

BREAK = 0x40d6f044
WRITE = 0x411488b4
READ = 0x41148768
MOUNT_FLAG = 0xa04cea848
LI_ADDR = 0xa07800000


class Rsp:
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX)
        self.s.settimeout(180)
        for _ in range(3600):
            try:
                self.s.connect(str(path)); break
            except (FileNotFoundError, ConnectionRefusedError): time.sleep(.05)
        else: raise RuntimeError('GDB socket unavailable')
        self.buf = b''

    def send(self, command):
        self.s.sendall(b'$'+command+b'#'+f'{sum(command)&255:02x}'.encode())
        assert self.s.recv(1) == b'+'

    def recv(self):
        while True:
            end = self.buf.find(b'#')
            if end >= 0 and len(self.buf) >= end+3:
                start = self.buf.index(b'$')
                body = self.buf[start+1:end]
                assert int(self.buf[end+1:end+3],16) == sum(body)&255
                self.buf = self.buf[end+3:]
                self.s.sendall(b'+'); return body.decode()
            data = self.s.recv(65536)
            assert data, 'GDB EOF'
            self.buf += data

    def cmd(self, text):
        self.send(text.encode()); return self.recv()

    def regs(self):
        data=bytes.fromhex(self.cmd('g'))
        return list(struct.unpack_from('<33Q', data))

    def setreg(self, index, value):
        assert self.cmd(f'P{index:x}={value.to_bytes(8,"little").hex()}') == 'OK'

    def memory(self, address, count):
        result = bytearray()
        while len(result) < count:
            size = min(1024, count - len(result))
            reply = self.cmd(f'm{address + len(result):x},{size:x}')
            if reply.startswith('E'):
                raise RuntimeError(f'GDB memory read {address + len(result):#x}+{size:#x}: {reply}')
            chunk = bytes.fromhex(reply)
            if len(chunk) != size:
                raise RuntimeError('GDB memory read returned an incomplete chunk')
            result.extend(chunk)
        return bytes(result)

    def run_to(self, address):
        assert self.cmd(f'Z0,{address:x},4') == 'OK'
        stop=self.cmd('c')
        assert stop.startswith('T05'), stop
        assert self.cmd(f'z0,{address:x},4') == 'OK'
        thread=re.search(r'thread:([0-9a-fp.]+);',stop)
        assert thread, stop
        assert self.cmd('Hg'+thread[1]) == 'OK'
        assert self.regs()[32] == address
        return stop

    def run_until_any(self, addresses):
        addresses = tuple(dict.fromkeys(addresses))
        for address in addresses:
            assert self.cmd(f'Z0,{address:x},4') == 'OK'
        stop = self.cmd('c')
        assert stop.startswith('T05'), stop
        regs = self.regs()
        for address in addresses:
            assert self.cmd(f'z0,{address:x},4') == 'OK'
        thread = re.search(r'thread:([0-9a-fp.]+);', stop)
        assert thread, stop
        assert self.cmd('Hg'+thread[1]) == 'OK'
        assert regs[32] in addresses, hex(regs[32])
        return regs

    def call(self, function, units):
        before=self.regs()
        self.setreg(0,0); self.setreg(1,units); self.setreg(2,LI_ADDR)
        self.setreg(30,BREAK); self.setreg(32,function)
        stop=self.run_to(BREAK)
        after=self.regs()
        assert after[31] == before[31], 'stack not restored'
        assert after[0]&0xffffffff == 0, f'function failed: {after[0]:x}'
        return dict(function=hex(function), stop=stop, result=after[0], stack=hex(after[31]))


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--inputs',required=True,help='Previous run manifest containing exact private input identities')
    ap.add_argument('--qemu',required=True)
    ap.add_argument('--output',required=True)
    ap.add_argument('--debug-li', help='Explicit serial-console-only derivative with upstream .json receipt')
    a=ap.parse_args()
    out=Path(a.output).resolve(); out.mkdir(parents=True,exist_ok=False)
    raw_inputs=json.loads(Path(a.inputs).read_text())['inputs']
    inputs={key: raw_inputs[key] for key in ('eg','loader','snor_user','li')}
    for key in ('eg','loader','li'):
        assert identity(inputs[key]['path']) == inputs[key]
    inputs['snor_user']=identity(inputs['snor_user']['path'])
    assert inputs['eg']['sha256'] == '0b53631396314e17e5b5a46a6758a35ae521c1e8bddc2fb59b61bcf72e4889f8'
    original_li=Path(inputs['li']['path']).read_bytes()
    debug_receipt=None
    if a.debug_li:
        debug_receipt=json.loads(Path(a.debug_li+'.json').read_text())
        assert debug_receipt['source_sha256'] == inputs['li']['sha256']
        assert debug_receipt['output_sha256'] == identity(a.debug_li)['sha256']
        derived=Path(a.debug_li).read_bytes()
        assert len(derived)==len(original_li)
        start,blocks=struct.unpack_from('<II',original_li,0x40)
        # Only the first DTB size and its reserved two-unit area may differ.
        restored=bytearray(derived)
        restored[0x48:0x4c]=original_li[0x48:0x4c]
        restored[start*2048:(start+blocks)*2048]=original_li[start*2048:(start+blocks)*2048]
        assert restored == original_li
        inputs['li_original']=inputs['li']; inputs['li']=identity(a.debug_li)
    li=Path(inputs['li']['path']).read_bytes()
    assert li[:4] == b'NISI' and struct.unpack_from('<I',li,0x10)[0] == 4
    units=max(sum(struct.unpack_from('<II',li,o)) for o in range(0x20,0x60,0x10))
    assert units*2048 == len(li)-2
    inputs['qemu']=identity(a.qemu)
    nand=out/'nand.img'; qmp=out/'qmp.sock'; gdb=out/'gdb.sock'
    machine='nikon-zf,loader='+inputs['loader']['path']+',snor-user='+inputs['snor_user']['path']+',nand='+str(nand)
    cmd=[a.qemu,'-machine',machine,'-cpu','cortex-a53','-smp','4','-bios',inputs['eg']['path'],
         '-device','loader,file='+inputs['li']['path']+',addr='+hex(LI_ADDR)+',force-raw=on',
         '-serial','file:'+str(out/'serial.log'),'-display','none','-monitor','none','-nic','none',
         '-no-reboot','-no-shutdown','-S','-gdb','unix:'+str(gdb)+',server=on,wait=off',
         '-qmp','unix:'+str(qmp)+',server=on,wait=off']
    report=dict(question='Can Zf native ANAND write and read back the complete LI container on a fresh emulated chip?',
        inputs=inputs,tool=identity(__file__),command=cmd,units=units,camera_operations=0,network_uploads=0,
        assumptions=['Inherited simulated NAND geometry and synchronous controller semantics.',
                     'Debugger calls are provisioning only, not native startup.'],
        debug_li_receipt=debug_receipt,status='planned')
    def save(): (out/'manifest.json').write_text(json.dumps(report,indent=2)+'\n')
    save()
    with (out/'qemu.log').open('wb') as log:
        process=subprocess.Popen(cmd,stdout=log,stderr=subprocess.STDOUT)
        try:
            r=Rsp(gdb); r.cmd('qSupported:multiprocess+'); r.cmd('?')
            report['stop']=r.run_to(BREAK)
            report['mount_flag']=r.memory(MOUNT_FLAG,1).hex()
            assert report['mount_flag'] == '00'
            assert r.memory(LI_ADDR,0x60) == li[:0x60], 'staging changed before mount'
            report['write']=r.call(WRITE,units)
            # A native read overwrites the staging, then QMP exports the full
            # destination while the guest is stopped for an independent compare.
            report['read']=r.call(READ,units)
            with socket.socket(socket.AF_UNIX) as qs:
                qs.settimeout(10); qs.connect(str(qmp)); f=qs.makefile('rwb',buffering=0); f.readline()
                for name,args in [('qmp_capabilities',{}),('human-monitor-command',dict(
                    **{'command-line':f'pmemsave {LI_ADDR:#x} {units*2048} "{out}/readback.bin"'}))]:
                    f.write((json.dumps(dict(execute=name,arguments=args))+'\n').encode())
                    while True:
                        response=json.loads(f.readline())
                        if 'return' in response or 'error' in response: break
                    assert 'error' not in response,response
            readback=(out/'readback.bin').read_bytes()
            assert readback == li[:units*2048], 'complete native readback mismatch'
            report['readback']=identity(out/'readback.bin')
            report['status']='complete_native_roundtrip_pass'
            r.s.close()
        except BaseException as e:
            report['status']='failed'; report['error']=repr(e)
            raise
        finally:
            process.terminate()
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired: process.kill(); process.wait()
            report['returncode']=process.returncode
            report['nand']=identity(nand) if nand.exists() else None
            report['input_recheck']={k:identity(v['path'])==v for k,v in inputs.items()}
            save()
    print(json.dumps(dict(output=str(out),status=report['status'])))


if __name__ == '__main__': main()

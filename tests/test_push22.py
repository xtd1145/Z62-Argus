"""Exercise compiled PTP handlers, CLI and card reader on virtual files only."""
from pathlib import Path
import sys
import struct
import zlib
import tempfile
from unittest.mock import patch
from host_vm import setup_vm, call_ptp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
import push
import card_update

CFG = ROOT/'artifacts/Z62BURST.CFG'
APP = ROOT/'artifacts/Z62APP.BIN'
A = 'A:\\Z62APP.BIN'
B = 'B:\\Z62APP.BIN'
DST = 'A:\\Z62BURST.CFG'
OK = 0x2001
BUSY = 0x2015
BAD = 0x2020


def reader_test():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        target = root/APP.name
        target.write_bytes(b'original')
        corrupt = root/'bad'
        corrupt.write_bytes(APP.read_bytes()[:-1]+b'!')
        try:
            card_update.update(root,corrupt)
            assert False
        except ValueError:
            assert target.read_bytes()==b'original'
        with patch('card_update.os.replace',side_effect=OSError('test failure')):
            try:
                card_update.update(root,APP)
                assert False
            except OSError:
                assert target.read_bytes()==b'original' and not list(root.glob('*.TMP'))
        card_update.update(root,APP)
        assert target.read_bytes()==APP.read_bytes()
        card_update.update(root,APP)
        assert [p.read_bytes() for p in root.glob('*.BAK')]==[b'original']*2


def run_push_tests(mas, module):
    hooks = {op:struct.unpack_from('<I',mas,off)[0]
             for op,off in [(0x100c,0x19708e4),(0x100d,0x19708ec)]}
    def new(files=None,slots=(1,0),fail=None):
        return setup_vm(mas,files or {},lambda i,t: slots[i],write_fail_mode=fail)

    def get(v,off):
        return struct.unpack('<I',v['mu'].mem_read(v['task_struct']+off,4))[0]

    def tx(v,op,payload):
        return call_ptp(v['mu'],hooks[op],payload)

    v=new()
    for op in hooks:
        assert tx(v,op,b'stock')==OK
    assert v['orig']==[0x107718ca,0x1077194a]
    print('PASS  H4  stock handlers')

    def client(v,drive=None,busy=0,source=CFG,expected=OK):
        saw=[]
        class Link:
            def open_session(self): pass
            def close_session(self): pass
            def transact_out(self,op,params,data):
                last=op==0x100d and data[6]&1
                inject=last and saw.count(BUSY)<busy
                old=get(v,0x44)
                v['mu'].mem_write(0xc1811e68, bytes([0 if inject else 2]))
                rc=tx(v,op,data)
                if inject:
                    assert rc==BUSY and get(v,0x38)==2 and get(v,0x44)==old
                saw.append(rc)
                return rc
        with patch('push.time.sleep'),patch('builtins.print'):
            try:
                push.push_file(Link(),source,source.name,256 if source==CFG else 16384,drive)
                assert expected==OK
            except RuntimeError as e:
                assert expected!=OK and (f'0x{expected:04x}' in str(e) or
                    (expected==BUSY and 'exhausted' in str(e))),str(e)
        assert get(v,0x50)==get(v,0x54)==0
        if len(saw)>1:
            ptr=max(v['allocated'])
            assert ptr in v['freed'] and v['allocated'][ptr]==len(push.prepare(source.name,source.read_bytes()))+128
        return saw

    blob=push.prepare(CFG.name,CFG.read_bytes())
    for boot in ('A','B'):
        for target in (None,'A','B'):
            v=new({boot+':\\Z62APP.BIN':module},(1,1))
            assert get(v,0x68)==ord(boot)
            client(v,target)
            assert v['disk'][(target or boot)+':\\'+CFG.name]==blob
    for slots,expected in [((1,0),'A'),((0,1),'B')]:
        v=new(slots=slots)
        assert get(v,0x68)==0
        client(v)
        assert v['disk'][expected+':\\'+CFG.name]==blob
    for slots,drive in [((1,1),None),((0,0),None),((1,0),'B'),((0,1),'A')]:
        v=new(slots=slots)
        client(v,drive,expected=0x2013)
        assert not v['write_attempts']
    corrupt=module[:-1]+bytes([module[-1]^1])
    v=new({A:corrupt,B:module},(1,1))
    assert get(v,0x28)==8 and not get(v,0x68) and not get(v,0x20)
    client(v,expected=0x2013)
    client(v,'B')
    for source in (APP,ROOT/'artifacts/Z62AF.FRM'):
        v=new()
        client(v,source=source)
        assert v['disk']['A:\\'+source.name]==source.read_bytes()
    print('PASS  H5  both boot drives, empty/single/ambiguous/absent, invalid A stops, real module and FRM')

    v=new({DST:b'old file'},fail='partial')
    client(v,expected=0x200c)
    assert not v['write_attempts'] and v['disk'][DST]==b'old file'
    for mode in ('partial','corrupt'):
        v=new(fail=mode)
        codes=client(v,expected=0x2002)
        assert codes.count(0x2002)==1 and BUSY not in codes and v['write_attempts']==[DST]
        assert get(v,0x38)==4 and get(v,0x3c)==4
    v=new()
    assert client(v,busy=1).count(BUSY)==1 and v['disk'][DST]==blob
    v=new()
    assert client(v,busy=5,expected=BUSY).count(BUSY)==5 and get(v,0x38)==0
    assert not v['write_attempts']
    crc=zlib.crc32(blob)
    def info(ver=3,name=CFG.name,fcrc=crc):
        return struct.pack('<IHHII16s',push.MAGIC,ver,0,len(blob),fcrc,name.encode())
    def send(seq=0,off=0,fcrc=crc,ccrc=crc):
        return struct.pack('<IHHIIIIII',push.MAGIC,3,1,seq,off,len(blob),len(blob),fcrc,ccrc)+blob
    for bad in (info(1),info(2),info(name='OTHER.CFG')):
        assert tx(v,0x100c,bad)==BAD
    for kw in ({'seq':1},{'off':1},{'ccrc':crc^1},{'fcrc':crc^1}):
        assert tx(v,0x100c,info(fcrc=kw.get('fcrc',crc)))==OK
        assert tx(v,0x100c,info())==BUSY
        assert tx(v,0x100d,send(**kw))==BAD and not get(v,0x50)
    assert not v['write_attempts']
    assert tx(v,0x100c,info())==OK
    v['disk'][DST]=b'appeared'
    assert tx(v,0x100d,send())==0x200c and v['disk'][DST]==b'appeared' and not v['write_attempts']
    slots=[1,0]
    v=new(slots=slots)
    assert tx(v,0x100c,info())==OK
    slots[:]=[0,1]
    assert tx(v,0x100d,send())==0x2013 and not v['write_attempts'] and not get(v,0x50)
    with patch('builtins.print'):
        reader_test()
    print('PASS  H6  file preservation, retry, readback, partial I/O, cancel, ordering, CRC, release and reader update')

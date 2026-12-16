"""Compare real loader calls, not wall-clock seconds. Requires local ROM inputs."""
from host_vm import setup_vm
from test_host_v2_unicorn import ROOT, _load_host_mas_from_fw
import struct

def check(label, mas, module, legacy):
    for mode,ready_ms in [(3,0),(3,421),(1,0),(0,0)]:
        ms=100 if legacy else 20
        vm=setup_vm(mas, {'B:\\Z62APP.BIN':module}, lambda i,t: i==1 and t*ms>=ready_ms, mode=mode)
        status,=struct.unpack('<I',vm['mu'].mem_read(vm['task_struct']+40,4))
        reads=vm['reads']
        wait=sum(vm['delays'])
        print(f'{label:5s} mode={mode} B_ready_ms={ready_ms:3d} requested_delay_ms={wait:5d} reads={len(reads):3d} bytes={sum(reads)} status={status}')
        assert all(t==ms for t in vm['delays'])
        if legacy and mode!=3:
            assert status==1 and not reads and wait==10000
        else:
            assert status==11 and len(reads)==((len(module)+511)//512 if legacy else 1)
            assert sum(reads)==len(module) and vm['ch_slot_at_main_entry']==[0]
            assert wait==(2000 if mode==0 else (ready_ms+ms-1)//ms*ms)

if __name__=='__main__':
    print('Unicorn, same module, stubbed FS and module entry. Delay calls only, no hardware timings.')
    a=ROOT/'artifacts'
    for label,fn in [('V1','Z6_2_0170_sdhost_flashed_v1.bin'),('V2.2','Z6_2_0170_sdhost.bin')]:
        check(label,_load_host_mas_from_fw(a/fn),(a/'Z62APP.BIN').read_bytes(),label=='V1')

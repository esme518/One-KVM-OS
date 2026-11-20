"""Boot disposable x86 guests and exercise real upload and online slot upgrades."""
import argparse
import hashlib
import http.server
import json
import logging
from pathlib import Path
import shlex
import shutil
import subprocess
import threading
import time
import urllib.request
import urllib.error
import urllib.parse
import paramiko

logging.getLogger('paramiko').setLevel(logging.CRITICAL)
p=argparse.ArgumentParser()
p.add_argument('--base',type=Path,required=True)
p.add_argument('--update',type=Path,required=True)
p.add_argument('--catalog',type=Path,required=True)
p.add_argument('--firmware',choices=['bios','uefi'],required=True)
p.add_argument('--ports',type=int,default=20200)
p.add_argument('--output',type=Path)
args=p.parse_args()
ROOT=Path(__file__).resolve().parents[1]
directory=args.output or ROOT/'work'/('vm-ota-'+args.firmware)
directory.parent.mkdir(parents=True,exist_ok=True)
directory.mkdir(exist_ok=False)
disk=directory/'disk.qcow2'
subprocess.run(['qemu-img','create','-f','qcow2','-F','qcow2','-b',str(args.base.resolve()),str(disk)],check=True)
command=['qemu-system-x86_64','-machine','q35,accel=tcg,smm=off','-cpu','max','-smp','2','-m','2048',
         '-display','none','-monitor','none','-serial','file:'+str(directory/'serial.log'),
         '-drive',f'file={disk},format=qcow2,if='+('ide' if args.firmware=='uefi' else 'virtio'),
         '-netdev',f'user,id=n,hostfwd=tcp:127.0.0.1:{args.ports+22}-:22,hostfwd=tcp:127.0.0.1:{args.ports+80}-:8080,hostfwd=tcp:127.0.0.1:{args.ports+81}-:8081',
         '-device','virtio-net-pci,netdev=n','-no-reboot']
if args.firmware=='uefi':
    shutil.copyfile('/usr/share/OVMF/OVMF_VARS_4M.fd',directory/'vars.fd')
    command+=['-drive','if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd',
              '-drive','if=pflash,format=raw,file='+str(directory/'vars.fd')]
password='1234'
report={'firmware':args.firmware,'engine':'QEMU TCG','cycles':[]}
server=None

def connect():
    deadline=time.monotonic()+240
    while time.monotonic()<deadline:
        if process.poll() is not None:
            raise RuntimeError('QEMU exited: '+(directory/'qemu.log').read_text())
        c=paramiko.SSHClient();c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            c.connect('127.0.0.1',port=args.ports+22,username='root',password=password,
                      look_for_keys=False,allow_agent=False,timeout=4,auth_timeout=8)
            return c
        except Exception:
            c.close();time.sleep(2)
    raise RuntimeError('SSH timeout')

def guest(cmd):
    stdin,stdout,stderr=client.exec_command(cmd,timeout=120)
    a,b=stdout.read().decode(),stderr.read().decode()
    result=stdout.channel.recv_exit_status()
    stdin.close();stdout.close();stderr.close()
    if result: raise RuntimeError(f'{cmd}: {result}\n{a}\n{b}')
    return a.strip()

def api(*argv):
    return json.loads(guest('/usr/libexec/one-kvm-upgrade '+' '.join(shlex.quote(str(x)) for x in argv)))

def request(port,path,data=None,headers=None):
    req=urllib.request.Request(f'http://127.0.0.1:{port}{path}',data=data,headers=headers or {})
    with urllib.request.urlopen(req,timeout=120) as r:
        return r.read()

def health():
    deadline=time.monotonic()+120
    while time.monotonic()<deadline:
        try:
            result=json.loads(request(args.ports+80,'/api/health'))
            assert result['status']=='ok'
            return result
        except Exception: time.sleep(2)
    raise RuntimeError('One-KVM health timeout')

# TCG needs longer to decode and hash a full 4 GiB installation image.
def state_until(expected,seconds=900):
    deadline=time.monotonic()+seconds
    previous=None
    while time.monotonic()<deadline:
        result=api('status')
        if result.get('phase')!=previous:
            previous=result.get('phase');print(previous,flush=True)
        if result.get('phase')==expected:return result
        if result.get('phase')=='failed':raise RuntimeError(json.dumps(result,ensure_ascii=False))
        time.sleep(2)
    raise RuntimeError('Upgrade state timeout: '+json.dumps(result))

def snapshot():
    login=json.loads(request(args.ports+80,'/api/auth/login',
        json.dumps({'username':'vmtest','password':'VmAccount2026!'}).encode(),
        {'Content-Type':'application/json'}))
    assert login['next']=='authenticated'
    return {'identity':json.loads(guest('cat /etc/one-kvm-os-release')),
            'cmdline':guest('cat /proc/cmdline'),
            'disk_prefix':guest("dd if=/dev/"+('sda' if args.firmware=='uefi' else 'vda')+" bs=512 count=512 2>/dev/null | sha256sum").split()[0],
            'shadow':guest('sha256sum /etc/shadow').split()[0],
            'keys':guest('sha256sum /etc/dropbear/dropbear_*_host_key'),
            'marker':guest('cat /mnt/shared/ota-marker'),
            'account':json.loads(request(args.ports+80,'/api/setup'))['initialized'],
            'account_authenticated':True}

try:
    log=(directory/'qemu.log').open('w')
    process=subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT)
    client=connect();health();print('base ready',flush=True)
    # Verify the installed adapter before sending any upload.
    deadline=time.monotonic()+90
    diagnostic=False
    while True:
        try:
            api('prepare',1024,'img.xz');break
        except RuntimeError:
            if not diagnostic:
                print('mount diagnostic:',guest('cat /proc/mounts'),flush=True);diagnostic=True
            if time.monotonic()>deadline:raise
            time.sleep(3)
    guest("printf preserved-data > /mnt/shared/ota-marker; uci set network.lan.vm_upgrade_marker=kept; uci commit network")
    secret='VmUpgradeRoot2026!'
    digest=subprocess.check_output(['openssl','passwd','-6','-stdin'],input=(secret+'\n').encode()).decode().strip()
    code="from pathlib import Path;p=Path('/etc/shadow');s=p.read_text().splitlines();s[0]='root:'+"+repr(digest)+"+':'+s[0].split(':',2)[2];p.write_text(chr(10).join(s)+chr(10))"
    guest('python3 -c '+shlex.quote(code));password=secret
    setup=request(args.ports+80,'/api/setup/init',json.dumps({'username':'vmtest','password':'VmAccount2026!'}).encode(),{'Content-Type':'application/json'})
    before=snapshot();assert before['account'];report['before']=before
    # Authenticated LuCI CGI streaming upload, followed by shared worker logic.
    auth=json.loads(request(args.ports+81,'/ubus',json.dumps({'jsonrpc':'2.0','id':1,'method':'call','params':['0'*32,'session','login',{'username':'root','password':password,'timeout':600}]}).encode(),{'Content-Type':'application/json'}))
    token=auth['result'][1]['ubus_rpc_session']
    deadline=time.monotonic()+480
    while not args.update.is_file() or subprocess.run(['xz','-t',str(args.update)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode:
        assert time.monotonic()<deadline,'Update packer did not finish'
        time.sleep(2)
    body=args.update.read_bytes()
    result=json.loads(request(args.ports+81,'/cgi-bin/one-kvm-upload',body,{'Content-Type':'application/x-xz','Authorization':'Bearer '+token}))
    print('upload:',result,flush=True)
    for cycle in range(2):
        if cycle:
            deadline=time.monotonic()+240
            while not list(args.catalog.glob('releases/vm/stable/*/manifest.json')):
                assert time.monotonic()<deadline,'Catalog publisher did not finish'
                time.sleep(2)
            # A local catalog exercises the exact online release schema and downloader.
            api('source','http://10.0.2.2:'+str(args.ports+400),'stable')
            class Handler(http.server.SimpleHTTPRequestHandler):
                def __init__(self,*a,**k):super().__init__(*a,directory=str(args.catalog),**k)
                def log_message(self,*a):pass
                def do_GET(self):
                    if urllib.parse.urlsplit(self.path).path=='/api/v1/releases':
                        manifest=next(args.catalog.glob('releases/vm/stable/*/manifest.json'))
                        entry=json.loads(manifest.read_text())
                        entry['manifest']='/'+str(manifest.relative_to(args.catalog))
                        data=json.dumps({'schema_version':2,'releases':[entry]}).encode()
                        self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
                    else:super().do_GET()
            server=http.server.ThreadingHTTPServer(('127.0.0.1',args.ports+400),Handler)
            threading.Thread(target=server.serve_forever,daemon=True).start()
            catalog=api('releases');print('catalog:',json.dumps(catalog)[:1000],flush=True)
            # The static catalog advertises a manifest under /releases/vm/stable/...
            manifest=next(args.catalog.glob('releases/vm/stable/*/manifest.json'))
            api('download','/'+str(manifest.relative_to(args.catalog)))
        ready=state_until('ready')
        assert ready['current_slot']==(2 if cycle==0 else 3)
        assert ready['sha256']==hashlib.sha256(body).hexdigest() if cycle==0 else True
        target=ready['target']
        api('start',ready['job_id'],ready['sha256'],'1' if cycle==0 else '0')
        state_until('rebooting',seconds=900)
        client.close();process.wait(timeout=120)
        process=subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT)
        client=connect();health()
        # boot-check runs late in startup and releases staged image files.
        booted=state_until('booted',seconds=120)
        after=snapshot()
        for key in ('disk_prefix','shadow','keys','marker','account','account_authenticated'):
            assert after[key]==before[key],(key,after[key],before[key])
        assert 'root=PARTUUID=' in after['cmdline']
        assert booted['running_slot']==(3 if cycle==0 else 2)
        marker=guest('uci -q get network.lan.vm_upgrade_marker || true')
        assert marker==('kept' if cycle==0 else '')
        report['cycles'].append({'mode':'upload' if cycle==0 else 'online','keep_settings':not cycle,
                                 'state':booted,'after':after,'data_preserved':True,'bootloader_and_gpt_unchanged':True})
        print('cycle passed',cycle,flush=True)
    report['status']='passed'
    guest('sync; poweroff');client.close();process.wait(timeout=120)
finally:
    if server:server.shutdown()
    if 'process' in globals() and process.poll() is None:process.terminate();process.wait(timeout=30)
    (directory/'verification.json').write_text(json.dumps(report,indent=2)+'\n')
print('PASS',args.firmware,flush=True)

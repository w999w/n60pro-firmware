#!/usr/bin/env python3
"""Prepare a pinned N60 Pro 2 GiB build; never reads router backups."""
import gzip, hashlib, json, os, pathlib, re, shutil, subprocess, tarfile, urllib.request, zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / 'openwrt'
LOCK = json.loads((ROOT/'source-lock.json').read_text(encoding='utf-8-sig'))
MODERN = LOCK.get('series') == '25.12'
OUT = ROOT/'output'
OUT.mkdir(exist_ok=True)

def run(*args, cwd=ROOT):
    subprocess.run(args, cwd=cwd, check=True)

def checkout(spec, path):
    path.mkdir(parents=True, exist_ok=True)
    run('git','init',str(path))
    run('git','-C',str(path),'remote','add','origin',spec['url'])
    run('git','-C',str(path),'fetch','--depth=1','origin',spec['commit'])
    run('git','-C',str(path),'checkout','--detach','FETCH_HEAD')

checkout(LOCK['firmware'], SRC)
feeds=json.loads((ROOT/'feeds-lock.json').read_text(encoding='utf-8-sig'))
feeds['istore']=LOCK['istore']
(SRC/'feeds.conf.default').write_text(''.join(f"src-git {k} {v['url']}^{v['commit']}\n" for k,v in feeds.items()))
run('./scripts/feeds','update','-a',cwd=SRC)
run('./scripts/feeds','install','-a',cwd=SRC)

for key, dest in [('openclash','openclash-src'),('argon','luci-theme-argon')] + [(k,k+'-src') for k in LOCK.get('extra_packages',[])]:
    checkout(LOCK[key], SRC/'package/custom'/dest)
# Bandix hard-codes the legacy 'network' menu path in three view files, but this
# firmware moves the menu under Statistics: the Settings button would then jump to
# a page that no longer exists. Repoint the route while the plugin is packaged.
bandix_views=None
for base in (SRC/'package/custom/bandix_ui-src/luci-app-bandix',
                 SRC/'package/custom/bandix_ui-src'):
    candidate=base/'htdocs/luci-static/resources/view/bandix'
    if candidate.is_dir():
        bandix_views=candidate
        break
assert bandix_views, 'Bandix views not found; the menu path fix cannot be applied'
legacy_route="'/cgi-bin/luci/admin/network/bandix/settings'"
statistics_route="L.url('admin', 'statistics', 'bandix', 'settings')"
for name in ('connection','dns','index'):
    view=bandix_views/(name+'.js')
    assert view.is_file(), f'Bandix view missing: {view}'
    text=view.read_text()
    assert text.count(legacy_route)==1, f'{name}.js: expected exactly one legacy menu route, got {text.count(legacy_route)}'
    view.write_text(text.replace(legacy_route,statistics_route))
    print(f'Bandix {name}.js: settings route repointed to statistics',flush=True)

# Feed copies of the legacy Argon packages must not shadow the pinned v3 theme.
# The v3 theme itself owns the argon-config translation package; leaving the
# legacy config app installed makes opkg resolve that translation to a missing
# luci-app-argon-config dependency during image assembly.
for name in ('luci-theme-argon', 'luci-app-argon-config', 'luci-app-mosdns', 'mosdns', 'geo2txt', 'luci-app-openclash'):
    for p in (SRC/'package/feeds').rglob(name):
        if p.is_symlink(): p.unlink()

# Start with upstream's MTK radio settings, discarding its multi-device targets.
base='' if MODERN else (SRC/'defconfig/mt7975-ipailna-high-power.config').read_text()
base='\n'.join(l for l in base.splitlines() if not l.startswith(('CONFIG_TARGET_', 'CONFIG_HAS_SUBTARGETS=')))
(SRC/'.config').write_text(base+'\n'+(ROOT/'config/extra.config').read_text())

dts=SRC/'target/linux/mediatek/dts/mt7986a-netcore-n60-pro.dts'
text=dts.read_text()
old='reg = <0 0x40000000 0 0x20000000>;'
assert text.count(old)==1, 'Unexpected memory declaration; review instead of guessing'
dts.write_text(text.replace(old,'reg = <0 0x40000000 0 0x80000000>;'))

mk=SRC/'target/linux/mediatek/image/filogic.mk'
text=mk.read_text()
match=re.search(r'define Device/netcore_n60-pro\n.*?\nendef',text,re.S)
assert match, 'N60 profile missing'
block=match.group()
assert ('sysupgrade.itb' if MODERN else 'sysupgrade.bin') in block and 'kmod-mt7915e' in block
patched=block.replace('kmod-mt7915e kmod-mt7986-firmware mt7986-wo-firmware','kmod-mt_wifi kmod-warp')
if not MODERN:
    mk.write_text(text[:match.start()]+patched+text[match.end():])

# Ship the two verified arm64 cores, with no subscriptions or personal settings.
def resolve_core_asset(key, spec):
    if spec.get('asset'):
        dl=f"https://github.com/{spec['repo']}/releases/download/{spec['release']}/{spec['asset']}"
        print(f"{key}: 使用锁定资产 {spec['asset']}",flush=True)
        return dl,spec.get('sha256')
    """解析内核下载地址。

    滚动发布（如 vernesong/mihomo 的 Prerelease-Alpha）会不断替换资产文件名，
    写死 URL 必然 404。这里允许用 repo/release/asset_pattern 在构建时解析当前文件；
    仍兼容原来的 url + sha256 固定写法。
    """
    if 'url' in spec:
        return spec['url'], spec.get('sha256')
    repo, tag, pattern = spec['repo'], spec['release'], spec['asset_pattern']
    headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'n60-build'}
    token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
    if token:
        headers['Authorization'] = 'Bearer ' + token
    rx = re.compile(pattern)
    names = []
    # 首选 API；拿不到（无 token 限流、权限不足等）就退回 release 页面解析
    try:
        url = f'https://api.github.com/repos/{repo}/releases/tags/{tag}'
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as resp:
            rel = json.load(resp)
        matches = [a for a in rel.get('assets', []) if rx.match(a['name'])]
        matches.sort(key=lambda a: a.get('created_at', ''), reverse=True)
        names = [a['name'] for a in matches]
        print(f'{key}: 通过 API 解析（{len(names)} 个匹配）', flush=True)
    except Exception as exc:
        print(f'{key}: API 解析失败（{exc}），改用 release 页面解析', flush=True)
        page = f'https://github.com/{repo}/releases/expanded_assets/{tag}'
        req = urllib.request.Request(page, headers={'User-Agent': 'n60-build'})
        with urllib.request.urlopen(req, timeout=60) as resp:
            html = resp.read().decode('utf-8', 'replace')
        found = re.findall(rf'/{re.escape(repo)}/releases/download/{re.escape(tag)}/([^"?#\\]+)', html)
        names = sorted({n for n in found if rx.match(n)})

    assert names, f'{key}: {repo}@{tag} 中没有匹配 {pattern} 的资产'
    chosen = names[0]
    dl = f'https://github.com/{repo}/releases/download/{tag}/{chosen}'
    print(f'{key}: 解析到 {chosen}', flush=True)
    return dl, spec.get('sha256')

# Use the core OpenClash itself publishes for meta: it is the same binary the
# plugin would download at runtime, and 13 MiB instead of the 55 MiB upstream
# release build, which keeps the squashfs image small.
CORE_URL='https://raw.githubusercontent.com/vernesong/OpenClash/core/master/meta/clash-linux-arm64.tar.gz'
archive=ROOT/'core.download'
run('curl','--fail','--location','--retry','4','--max-time','300','--output',str(archive),CORE_URL)
print(f'core: SHA256={hashlib.sha256(archive.read_bytes()).hexdigest()}',flush=True)
dest=SRC/'files/etc/openclash/core/clash_meta'
dest.parent.mkdir(parents=True,exist_ok=True)
with tarfile.open(archive,'r:gz') as tf:
    member=next((m for m in tf.getmembers() if m.isfile() and 'clash' in pathlib.PurePosixPath(m.name).name),None)
    assert member is not None,'core archive contains no clash binary'
    with tf.extractfile(member) as src, dest.open('wb') as dst:
        shutil.copyfileobj(src,dst)
dest.chmod(0o755)
archive.unlink()

# Dashboards ship inside the image as well: they are replaced wholesale on every
# plugin update, and downloading them at runtime costs the small overlay partition.
DASHBOARDS={
    'metacubexd': ('https://github.com/MetaCubeX/metacubexd/releases/download/v1.278.1/compressed-dist.tgz','tgz',None),
    'zashboard': ('https://github.com/Zephyruso/zashboard/releases/download/v3.30.0/dist-cdn-fonts.zip','zip','dist'),
}
ui_dir=SRC/'files/usr/share/openclash/ui'
for name,(url,kind,strip) in DASHBOARDS.items():
    archive=ROOT/(name+'.download')
    run('curl','--fail','--location','--retry','4','--max-time','300','--output',str(archive),url)
    target=ui_dir/name
    if target.exists(): shutil.rmtree(target)
    target.mkdir(parents=True,exist_ok=True)
    if kind=='tgz':
        with tarfile.open(archive,'r:gz') as tf:
            for m in tf.getmembers():
                if not m.isfile(): continue
                rel=pathlib.PurePosixPath(m.name)
                if rel.is_absolute() or '..' in rel.parts: continue
                dest=target.joinpath(*rel.parts)
                dest.parent.mkdir(parents=True,exist_ok=True)
                with tf.extractfile(m) as src, dest.open('wb') as out: shutil.copyfileobj(src,out)
    else:
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                if info.is_dir(): continue
                rel=pathlib.PurePosixPath(info.filename)
                if rel.is_absolute() or '..' in rel.parts: continue
                parts=rel.parts[1:] if (strip and rel.parts and rel.parts[0]==strip) else rel.parts
                if not parts: continue
                dest=target.joinpath(*parts)
                dest.parent.mkdir(parents=True,exist_ok=True)
                with zf.open(info) as src, dest.open('wb') as out: shutil.copyfileobj(src,out)
    assert (target/'index.html').is_file(),f'{name}: index.html missing after unpack'
    archive.unlink()
    print(f'{name}: dashboard packaged into image',flush=True)


defaults=SRC/'files/etc/uci-defaults/99-n60-generic'
defaults.parent.mkdir(parents=True,exist_ok=True)
defaults.write_text('''#!/bin/sh
uci set system.@system[0].hostname=N60Pro
uci set system.@system[0].timezone=CST-8
uci set system.@system[0].zonename=Asia/Shanghai
uci commit system
uci -q set dropbear.@dropbear[0].DirectInterface=lan
uci -q delete dropbear.@dropbear[0].Interface
uci -q commit dropbear
uci set network.lan.proto=static
uci set network.lan.ipaddr=192.168.6.1
uci set network.lan.netmask=255.255.255.0
uci commit network
uci -q set openclash.config.enable=0
uci -q set openclash.config.core_type=Smart
uci -q commit openclash
uci -q set bandix.traffic.enabled=1
uci -q set bandix.traffic.traffic_enable_storage=0
uci -q set bandix.general.data_dir=/tmp/bandix
uci -q set bandix.general.tc_backend=netlink
uci -q commit bandix
# Spin the external disk down after 10 idle minutes (handled by hd-idle).
uci -q set hd-idle.@hd-idle[0].disk=sda
uci -q set hd-idle.@hd-idle[0].enabled=1
uci -q set hd-idle.@hd-idle[0].idle_time_interval=10
uci -q set hd-idle.@hd-idle[0].idle_time_unit=minutes
uci -q commit hd-idle
# HTTPS on by default: generate a self-signed cert first, then decide whether
# to force the redirect. uhttpd appends -q whenever listen_https is non-empty,
# without checking that the cert is usable; redirecting to a dead 443 would
# lock the web UI out, so only enable it once both files really exist.
if [ ! -s /etc/uhttpd.crt ] || [ ! -s /etc/uhttpd.key ]; then
    px5g selfsigned -der -days 397 -newkey ec -pkeyopt ec_paramgen_curve:P-256 \\
        -keyout /etc/uhttpd.key -out /etc/uhttpd.crt \\
        -subj /C=ZZ/ST=Somewhere/L=Unknown/CN=N60Pro \\
        -addext extendedKeyUsage=serverAuth \\
        -addext subjectAltName=DNS:N60Pro \\
        -addext subjectAltName=IP:192.168.6.1 >/dev/null 2>&1
    chmod 600 /etc/uhttpd.key 2>/dev/null
    chmod 644 /etc/uhttpd.crt 2>/dev/null
fi
uci -q delete uhttpd.main.listen_https
if [ -s /etc/uhttpd.crt ] && [ -s /etc/uhttpd.key ]; then
    uci -q add_list uhttpd.main.listen_https=0.0.0.0:443
    uci -q add_list uhttpd.main.listen_https='[::]:443'
    uci -q set uhttpd.main.redirect_https=1
else
    # No usable cert: keep plain HTTP reachable instead of redirecting nowhere.
    uci -q set uhttpd.main.redirect_https=0
fi
uci -q commit uhttpd
for svc in openclash mosdns ksmbd watchcat taskplan; do
    [ ! -x /etc/init.d/$svc ] || /etc/init.d/$svc disable
done
for svc in bandix collectd hd-idle; do
    [ ! -x /etc/init.d/$svc ] || /etc/init.d/$svc enable
done
# ---- LEDs: power / net(E) / USB / data / WiFi, left to right ----
# Pure GPIO LEDs (max_brightness=1, no PWM anywhere), so brightness is not
# adjustable; only on/off and blink rate. Keep the stock mdio port LEDs.
uci -q set system.led_power=led
uci -q set system.led_power.name='Power'
uci -q set system.led_power.sysfs='blue:power'
uci -q set system.led_power.trigger='default-on'
uci -q set system.led_net=led
uci -q set system.led_net.name='Net'
uci -q set system.led_net.sysfs='blue:wan'
uci -q set system.led_net.trigger='netdev'
uci -q set system.led_net.mode='link'
uci -q set system.led_net.dev='eth1'
uci -q set system.led_usb=led
uci -q set system.led_usb.name='USB'
uci -q set system.led_usb.sysfs='blue:usb'
uci -q set system.led_usb.trigger='none'
uci -q set system.led_usb.default='0'
uci -q set system.led_data=led
uci -q set system.led_data.name='Data'
uci -q set system.led_data.sysfs='blue:wps'
uci -q set system.led_data.trigger='timer'
uci -q set system.led_data.delayon='200'
uci -q set system.led_data.delayoff='600'
uci -q set system.led_wlan=led
uci -q set system.led_wlan.name='WLAN'
uci -q set system.led_wlan.sysfs='blue:wlan'
uci -q set system.led_wlan.trigger='default-on'
uci -q commit system
# usbled runs after the led service: led resets blue:usb to 0 on start while
# USB hotplug fires earlier, so the USB lamp would stay dark after reboot.
[ -x /etc/init.d/usbled ] && /etc/init.d/usbled enable
# Pick data dirs by disk presence, then stage OpenClash onto tmpfs.
# Use the boot variant here: it only edits config and never races the
# about-to-start bandix service for port 8686.
[ -x /usr/sbin/bandix-datadir-boot.sh ] && /usr/sbin/bandix-datadir-boot.sh
[ -x /usr/sbin/openclash-datadir.sh ] && /usr/sbin/openclash-datadir.sh
# Move the Bandix panel from Network to Statistics if the stock menu is still
# in place; the shipped menu file is patched below, this only re-applies it
# after package upgrades that may restore the original.
if [ -f /usr/share/luci/menu.d/luci-app-bandix.json ] && \
   ! grep -q 'admin/statistics/bandix' /usr/share/luci/menu.d/luci-app-bandix.json; then
    sed -i 's#"admin/network/bandix"#"admin/statistics/bandix"#; \
            s#"path": "admin/network/bandix/index"#"path": "admin/statistics/bandix/index"#; \
            s#"admin/network/bandix/#"admin/statistics/bandix/#g' \
        /usr/share/luci/menu.d/luci-app-bandix.json
    rm -f /tmp/luci-indexcache*
fi
exit 0
''')
defaults.chmod(0o755)

# 数据目录选择脚本：镜像不假定一定有外接硬盘，两处都做在线检测。
datadir_helpers=SRC/'files/usr/sbin'
datadir_helpers.mkdir(parents=True,exist_ok=True)
(datadir_helpers/'bandix-datadir.sh').write_text('''#!/bin/sh
# Prefer the disk when it is mounted so history persists; fall back to tmpfs.
DISK_DIR="/mnt/sda1/bandix"
TMP_DIR="/tmp/bandix"
want="$TMP_DIR"
if mountpoint -q /mnt/sda1 2>/dev/null; then
	mkdir -p "$DISK_DIR" 2>/dev/null && want="$DISK_DIR"
fi
mkdir -p "$want" 2>/dev/null
current=$(uci -q get bandix.general.data_dir)
if [ "$current" != "$want" ]; then
	uci -q set bandix.general.data_dir="$want"
	if [ "$want" = "$DISK_DIR" ]; then
		uci -q set bandix.traffic.traffic_enable_storage=1
	else
		uci -q set bandix.traffic.traffic_enable_storage=0
	fi
	uci -q commit bandix
fi
exit 0
''')
# rc.local 在 bandix 服务(99)之后执行，此时实例已占用 8686；
# 这里只改配置，不重启服务，否则新进程会因 "Address in use" 停在半死状态。
(datadir_helpers/'bandix-datadir-boot.sh').write_text('''#!/bin/sh
# Called from rc.local after the bandix service already started; only fix the
# config, never restart, or the new instance loses the 8686 bind.
DISK_DIR="/mnt/sda1/bandix"
TMP_DIR="/tmp/bandix"
want="$TMP_DIR"
if mountpoint -q /mnt/sda1 2>/dev/null; then
	mkdir -p "$DISK_DIR" 2>/dev/null && want="$DISK_DIR"
fi
mkdir -p "$want" 2>/dev/null
current=$(uci -q get bandix.general.data_dir)
if [ "$current" != "$want" ]; then
	uci -q set bandix.general.data_dir="$want"
	if [ "$want" = "$DISK_DIR" ]; then
		uci -q set bandix.traffic.traffic_enable_storage=1
	else
		uci -q set bandix.traffic.traffic_enable_storage=0
	fi
	uci -q commit bandix
	# Start only when nothing is running, so we never race with a live instance.
	if ! pidof bandix >/dev/null 2>&1; then
		[ -x /etc/init.d/bandix ] && /etc/init.d/bandix start >/dev/null 2>&1
	fi
fi
exit 0
''')
(datadir_helpers/'openclash-datadir.sh').write_text('''#!/bin/sh
# Stage the volatile OpenClash data (providers/rules) on tmpfs and point the
# symlinks there. The clash binary stays on flash:
# it is a read-only static file that the image already ships at
# /etc/openclash/core/clash_meta. Symlinking it to tmpfs was wrong - tmpfs is
# wiped on boot, which forced an extra flash copy just to survive reboots.
TMP_ROOT="/tmp/openclash"
DISK_ROOT="/mnt/sda1/openclash"
for d in providers rules data; do mkdir -p "$TMP_ROOT/$d" 2>/dev/null; done
copy_missing() {
	[ -d "$1" ] || return 0
	for f in "$1"/*; do
		[ -e "$f" ] || continue
		b=$(basename "$f")
		[ -e "$2/$b" ] || cp -a "$f" "$2/" 2>/dev/null
	done
}
# Prefer the disk copy when present: the user may have customised providers.
if mountpoint -q /mnt/sda1 2>/dev/null && [ -d "$DISK_ROOT" ]; then
	copy_missing "$DISK_ROOT/providers" "$TMP_ROOT/providers"
	copy_missing "$DISK_ROOT/rules" "$TMP_ROOT/rules"
fi
cd /etc/openclash 2>/dev/null || exit 0
# Only volatile dirs are relinked; core must stay a real directory.
for pair in "proxy_provider:providers" "rule_provider:rules"; do
	link="${pair%%:*}"; target="${pair##*:}"
	if [ -h "$link" ] || [ -e "$link" ]; then rm -rf "$link" 2>/dev/null || continue; fi
	ln -sf "$TMP_ROOT/$target" "$link"
done
# Self-heal: if a previous run left core as a symlink into tmpfs, restore the
# real directory so the shipped binary is used directly.
if [ -h core ]; then
	rm -f core 2>/dev/null
	mkdir -p core
	[ -f /tmp/openclash/core/clash_meta ] && cp -f /tmp/openclash/core/clash_meta core/ 2>/dev/null
	[ -f "$DISK_ROOT/core/clash_meta" ] && [ ! -f core/clash_meta ] && \
		cp -f "$DISK_ROOT/core/clash_meta" core/ 2>/dev/null
	chmod 755 core/clash_meta 2>/dev/null
fi
exit 0
''')
for f in datadir_helpers.iterdir(): f.chmod(0o755)

# 插拔硬盘时重新判定数据目录，只有真的变了才重启 bandix。
hotplug=SRC/'files/etc/hotplug.d/block/90-bandix-datadir'
hotplug.parent.mkdir(parents=True,exist_ok=True)
hotplug.write_text('''#!/bin/sh
[ -x /usr/sbin/bandix-datadir.sh ] || exit 0
case "$DEVNAME" in sda*) ;; *) exit 0 ;; esac
before=$(uci -q get bandix.general.data_dir)
/usr/sbin/bandix-datadir.sh
[ "$before" = "$(uci -q get bandix.general.data_dir)" ] && exit 0
# Let the old instance release 8686 before starting the replacement.
sleep 2
[ -x /etc/init.d/bandix ] && /etc/init.d/bandix restart >/dev/null 2>&1
exit 0
''')
hotplug.chmod(0o755)

# USB 指示灯：内核没有 usbdev 触发器可用，只能靠 hotplug 脚本点亮。
usb_led=SRC/'files/etc/hotplug.d/usb/10-usb-led'
usb_led.parent.mkdir(parents=True,exist_ok=True)
usb_led.write_text('''#!/bin/sh
# Light blue:usb while any non-hub USB device is present, else turn it off.
LED=/sys/class/leds/blue:usb/brightness
[ -e "$LED" ] || exit 0

present=0
for dev in /sys/bus/usb/devices/*; do
	[ -f "$dev/idVendor" ] || continue
	# bDeviceClass 09 = Hub, skip root hubs
	[ "$(cat "$dev/bDeviceClass" 2>/dev/null)" = "09" ] && continue
	present=1
	break
done

echo "$present" > "$LED" 2>/dev/null
exit 0
''')
usb_led.chmod(0o755)

# usbled 在 led 服务(96)之后运行(97)，重新求值 USB 灯，
# 否则 led 启动时把 blue:usb 复位为 0，重启后该灯不亮。
usbled=SRC/'files/etc/init.d/usbled'
usbled.parent.mkdir(parents=True,exist_ok=True)
usbled.write_text('''#!/bin/sh /etc/rc.common
# Re-evaluate the USB LED after the led service started: led resets
# blue:usb to 0 on start, while USB hotplug events fire earlier.
START=97
STOP=10

start() {
	[ -x /etc/hotplug.d/usb/10-usb-led ] && /etc/hotplug.d/usb/10-usb-led
}

boot() { start; }
restart() { start; }
''')
usbled.chmod(0o755)

# OpenClash 数据目录准备：必须在 OpenClash(99) 之前运行(40)，
# 调用 openclash-datadir.sh 把 providers/rules 铺到 tmpfs，且绝不把 core 软链到 tmpfs。
oc_datadir=SRC/'files/etc/init.d/openclash-datadir'
oc_datadir.parent.mkdir(parents=True,exist_ok=True)
oc_datadir.write_text('''#!/bin/sh /etc/rc.common
START=40
STOP=90
USE_PROCD=0

start() {
	[ -x /usr/sbin/openclash-datadir.sh ] && /usr/sbin/openclash-datadir.sh
}

boot() { start; }
restart() { start; }
reload() { start; }
''')
oc_datadir.chmod(0o755)

# Bandix 面板挪到「统计」下，与「图表」「设置」并列。
bandix_menu=SRC/'files/usr/share/luci/menu.d/luci-app-bandix.json'
bandix_menu.parent.mkdir(parents=True,exist_ok=True)
bandix_menu.write_text('''{
	"admin/statistics/bandix": {
		"title": "Bandix",
		"order": 15,
		"action": {
			"type": "alias",
			"path": "admin/statistics/bandix/index"
		},
		"depends": {
			"acl": [ "luci-app-bandix" ],
			"uci": { "bandix": true }
		}
	},
	"admin/statistics/bandix/index": {
		"title": "Status",
		"order": 10,
		"action": {
			"type": "view",
			"path": "bandix/index"
		}
	},
	"admin/statistics/bandix/connection": {
		"title": "Connections",
		"order": 15,
		"action": {
			"type": "view",
			"path": "bandix/connection"
		}
	},
	"admin/statistics/bandix/dns": {
		"title": "DNS",
		"order": 20,
		"action": {
			"type": "view",
			"path": "bandix/dns"
		}
	},
	"admin/statistics/bandix/settings": {
		"title": "Settings",
		"order": 25,
		"action": {
			"type": "view",
			"path": "bandix/settings"
		}
	}
}
''')
bandix_menu.chmod(0o644)

# --- persistent OpenClash tuning and dashboard readability ------------------
asset_dir=ROOT/'scripts/assets'
files_root=SRC/'files'
(files_root/'usr/sbin').mkdir(parents=True,exist_ok=True)
for name,mode in [('openclash-tune.rb',0o755),('n60-metacubexd-theme.sh',0o755)]:
    dest=files_root/'usr/sbin'/name
    dest.write_text((asset_dir/name).read_text())
    dest.chmod(mode)

oc_rules=files_root/'etc/openclash/custom/openclash_custom_rules.list'
oc_rules.parent.mkdir(parents=True,exist_ok=True)
oc_rules.write_text("""rules:
  - RULE-SET,douyin,DIRECT
  - RULE-SET,meituan,DIRECT
  - DOMAIN,i.snssdk.com,DIRECT
  - DOMAIN,ecomuser.snssdk.com,DIRECT
  - IP-CIDR,170.9.9.11/32,DIRECT,no-resolve
  - IP-CIDR,120.46.207.163/32,DIRECT,no-resolve
  - RULE-SET,xiaomi,DIRECT
  - RULE-SET,deepseek,DIRECT
  - RULE-SET,category-games@cn,DIRECT
  - RULE-SET,category-games-!cn,DIRECT
  - RULE-SET,apple,DIRECT
""")
oc_rules.chmod(0o644)

# No weekly reboot: an unclean shutdown while OpenClash was writing its cache
# left the UBIFS root filesystem read-only on the device.
cron=files_root/'etc/crontabs/root'
cron.parent.mkdir(parents=True,exist_ok=True)
cron.write_text("""0 3 * * * /usr/bin/lua /usr/share/openclash/openclash_version.lua 0 1 1 >/dev/null 2>&1 # n60-openclash-version-check
0 4 * * * /usr/sbin/n60-metacubexd-theme.sh >/dev/null 2>&1 # n60-metacubexd-theme
""")
cron.chmod(0o600)

hook=files_root/'etc/uci-defaults/99-n60-generic'
hook.write_text(hook.read_text()+'''
# Re-apply the persistent OpenClash tuning after every config generation.
OC_HOOK=/etc/openclash/custom/openclash_custom_overwrite.sh
if [ -f "$OC_HOOK" ] && ! grep -q n60-openclash-tune "$OC_HOOK"; then
    # The stock hook ends with 'exit 0', so insert the call before that line
    # instead of appending to the end of the file.
    awk 'BEGIN{done=0} /^exit 0[[:space:]]*$/ && !done {print "# n60: probe URLs and Microsoft Store direct rules"; print "[ -x /usr/sbin/n60-openclash-tune.rb ] && /usr/sbin/n60-openclash-tune.rb"; done=1} {print}' "$OC_HOOK" > /tmp/n60-oc-hook.$ && cat /tmp/n60-oc-hook.$ > "$OC_HOOK" && rm -f /tmp/n60-oc-hook.$
    grep -q n60-openclash-tune "$OC_HOOK" || echo '[ -x /usr/sbin/n60-openclash-tune.rb ] && /usr/sbin/n60-openclash-tune.rb' >> "$OC_HOOK"
fi
[ -x /usr/sbin/n60-openclash-tune.rb ] && /usr/sbin/n60-openclash-tune.rb
[ -x /usr/sbin/n60-metacubexd-theme.sh ] && /usr/sbin/n60-metacubexd-theme.sh
''')
run('make','defconfig',cwd=SRC)
config=(SRC/'.config').read_text()

for name in ['.config','tmp/.packageinfo','tmp/.config-package.in']:
    path=SRC/name
    if path.exists(): shutil.copy2(path,OUT/('diagnostic-'+path.name.lstrip('.')))
meta=(SRC/'tmp/.packageinfo').read_text()
for name in ['luci-app-store','luci-lib-taskd','taskd','luci-lib-xterm']:
    match=re.search(r'^Package: '+re.escape(name)+r'\n.*?(?=\nPackage: |\Z)',meta,re.M|re.S)
    print('DEPENDENCY DIAGNOSTIC',name,match.group(0)[:3000] if match else 'NOT IN PACKAGE METADATA',flush=True)
print('ALL DROPPED REQUESTED PACKAGES:',[sym for sym in re.findall(r'^CONFIG_PACKAGE_(.+)=y$',(ROOT/'config/extra.config').read_text(),re.M) if f'CONFIG_PACKAGE_{sym}=y' not in config],flush=True)

required=['TARGET_mediatek_filogic_DEVICE_netcore_n60-pro','PACKAGE_luci-app-store','PACKAGE_luci-app-openclash','PACKAGE_kmod-mt_wifi','PACKAGE_luci-app-mtwifi-cfg','PACKAGE_luci-app-timewol','PACKAGE_luci-theme-argon','PACKAGE_luci-i18n-argon-config-zh-cn']
if MODERN:
    required=[s for s in required if s not in ('PACKAGE_kmod-mt_wifi','PACKAGE_luci-app-mtwifi-cfg','PACKAGE_luci-app-timewol')]
    required += ['PACKAGE_kmod-mt7915e']
    required += [l.strip().split('=')[0].removeprefix('CONFIG_') for l in (ROOT/'config/extra.config').read_text().splitlines() if l.startswith('CONFIG_PACKAGE_') and l.endswith('=y')]
for sym in required:
    assert f'CONFIG_{sym}=y' in config, f'Mandatory symbol lost: {sym}'
assert 'CONFIG_CCACHE=y' in config, 'Compiler cache was not enabled'
# Check selected package definitions before any expensive compilation starts.
selected=set(re.findall(r'^CONFIG_PACKAGE_(.+)=y$',config,re.M))
metadata=(SRC/'tmp/.packageinfo').read_text()
definitions={}
for stanza in metadata.split('\n\n'):
    name=re.search(r'^Package: (.+)$',stanza,re.M)
    if name:
        definitions.setdefault(name.group(1),[]).append(stanza)
duplicates={name:len(definitions[name]) for name in selected if len(definitions.get(name,[]))>1}
assert not duplicates, f'Duplicate selected package definitions: {duplicates}'
provided=set(selected)
for name in selected:
    for stanza in definitions.get(name,[]):
        for aliases in re.findall(r'^Provides: (.+)$',stanza,re.M):
            provided.update(alias.split('=')[0].lstrip('@') for alias in aliases.replace(',',' ').split())
missing=[]
for name in selected:
    for stanza in definitions.get(name,[]):
        for deps in re.findall(r'^Depends: (.+)$',stanza,re.M):
            for dep in deps.split():
                # Conditional/virtual dependencies are resolved by Kconfig;
                # check only unconditional, direct package dependencies here.
                if dep.startswith('+') and not any(c in dep for c in ':@|()'):
                    dep=dep[1:]
                    if dep not in provided:
                        missing.append((name,dep))
assert not missing, f'Selected packages have unselected direct dependencies: {missing}'
(OUT/'preflight.json').write_text(json.dumps({'series':LOCK.get('series'),'firmware_commit':LOCK['firmware']['commit'],'selected_package_count':len(selected),'duplicate_definitions':duplicates,'missing_direct_dependencies':missing,'lan':'192.168.6.1','full_compile_completed':False},indent=2))
shutil.copy2(SRC/'.config',OUT/'build.config')
with (OUT/'diffconfig').open('w') as f: subprocess.run(['./scripts/diffconfig.sh'],cwd=SRC,stdout=f,check=True)
for name in ['source-lock.json','feeds-lock.json']: shutil.copy2(ROOT/name,OUT/name)
with (OUT/'device-changes.patch').open('w') as f: subprocess.run(['git','diff','--','target'],cwd=SRC,stdout=f,check=True)
print('Pinned source, packages, 2 GiB RAM and unchanged partition layout prepared.')

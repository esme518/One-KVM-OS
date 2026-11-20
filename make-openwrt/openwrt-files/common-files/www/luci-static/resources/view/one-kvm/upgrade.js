'use strict';
'require view';
'require fs';
'require ui';
'require poll';
'require request';
'require rpc';

function action(args) {
    return fs.exec('/usr/libexec/one-kvm-upgrade', args).then(function(res) {
        var data;
        try { data = JSON.parse(res.stdout); }
        catch (e) { throw new Error(res.stderr || '升级服务没有返回有效结果'); }
        if (res.code || (data.error && !data.phase)) throw new Error(data.error || res.stderr || '升级服务执行失败');
        return data;
    });
}

var phases = {idle: '等待选择固件', uploading: '正在上传固件', downloading: '正在下载固件', unpacking: '正在解压镜像', hashing: '正在计算镜像摘要', checking: '正在校验设备和镜像内容', ready: '镜像校验通过', starting: '正在启动升级',
    validating: '再次校验镜像', backing_up: '停止服务并备份配置', writing_rootfs: '写入备用系统分区',
    rebooting: '已切换启动分区，正在重启', booted: '已启动新系统', failed: '升级失败'};

return view.extend({
    load: function() { return Promise.all([action(['status']), action(['info'])]); },
    showState: function(state) {
        this.state = state;
        this.status.textContent = (phases[state.phase] || state.phase) + (state.error ? '：' + state.error : '');
        var measurable = ['uploading', 'downloading', 'unpacking', 'hashing'].indexOf(state.phase) >= 0;
        var completed = state.phase === 'downloading' ? (state.downloaded_bytes || 0) : (state.completed_bytes || 0);
        if (measurable && state.total_bytes) {
            this.status.textContent += ' · ' + Math.min(100, Math.floor(100 * completed / state.total_bytes)) + '% · ' +
                (completed / 1048576).toFixed(1) + ' / ' + (state.total_bytes / 1048576).toFixed(1) + ' MiB';
            if (state.bytes_per_second > 0) this.status.textContent += ' · ' + (state.bytes_per_second / 1048576).toFixed(1) + ' MiB/s';
        }
        var busy = this.uploading || ['uploading', 'downloading', 'unpacking', 'hashing', 'checking', 'starting', 'validating', 'backing_up', 'writing_rootfs', 'rebooting'].indexOf(state.phase) >= 0;
        this.upload.disabled = busy || !L.hasViewPermission();
        this.download.disabled = busy || !this.versions.value || !L.hasViewPermission();
        this.check.disabled = busy || !this.info.online_configured;
        this.source.disabled = busy || !L.hasViewPermission();
        this.details.disabled = state.phase !== 'ready' || !L.hasViewPermission();
        this.keep.disabled = busy || !L.hasViewPermission();
        this.versions.disabled = busy;
        this.progress.hidden = !busy;
        this.progress.setAttribute('aria-label', phases[state.phase] || '固件升级进度');
        if (measurable && state.total_bytes) {
            this.progress.max = state.total_bytes;
            this.progress.value = completed;
        } else {
            this.progress.removeAttribute('value');
        }
        if (state.phase === 'ready' && this.confirmed !== state.job_id) {
            this.confirmed = state.job_id;
            this.confirmImage(state);
        }
        if (state.phase === 'rebooting' && !this.reconnecting) {
            this.reconnecting = true;
            ui.showModal('正在重启', [E('p', {class: 'spinning'}, '新系统启动后将重新连接。')]);
            ui.awaitReconnect(window.location.host);
        }
    },
    confirmImage: function(state) {
        var keep = E('input', {type: 'checkbox', checked: this.keep.checked ? 'checked' : null});
        ui.showModal('确认固件升级', [
            E('p', {}, '镜像已通过设备、分区布局及内核校验。请核对文件摘要与构建输出。'),
            E('p', {}, '内核：' + state.image.kernel + '；当前槽位：' + state.current_slot + '；目标：' + state.target),
            E('p', {}, state.release ? '在线版本：' + state.release.version + '（SHA256 校验通过）' : '来源：本地上传'),
            E('p', {style: 'white-space:pre-wrap'}, state.release ? state.release.notes : ''),
            E('pre', {style: 'white-space:pre-wrap;word-break:break-all'}, 'SHA256: ' + state.sha256),
            E('label', {class: 'one-kvm-upgrade-keep'}, [keep, ' 保留网络及系统配置']),
            E('p', {}, 'SSH 密码、主机密钥和 SHARED 中的 One-KVM / Docker 数据会保留。升级完成后自动重启。请保持供电。'),
            E('div', {class: 'right'}, [
                E('button', {class: 'btn', click: ui.hideModal}, '取消'), ' ',
                E('button', {class: 'btn cbi-button-action', click: ui.createHandlerFn(this, function() {
                    this.keep.checked = keep.checked;
                    return action(['start', state.job_id, state.sha256, keep.checked ? '1' : '0'])
                        .then(function() { ui.hideModal(); })
                        .catch(function(e) { ui.addNotification(null, E('p', {}, e.message)); });
                })}, '开始升级')
            ])
        ]);
    },
    handleUpload: function() {
        var input = E('input', {type: 'file', accept: '.img,.img.xz'});
        ui.showModal('上传固件', [
            E('p', {}, '支持 .img / .img.xz，推荐上传 .img.xz，无需解压。'), input,
            E('div', {class: 'right'}, [
                E('button', {class: 'btn', click: ui.hideModal}, '取消'), ' ',
                E('button', {class: 'btn cbi-button-action', click: ui.createHandlerFn(this, function() {
                    return this.uploadFile(input.files[0]);
                })}, '上传')
            ])
        ]);
    },
    uploadFile: function(file) {
        if (!file || !/\.img(?:\.xz)?$/i.test(file.name)) {
            ui.addNotification(null, E('p', {}, '请选择 .img 或 .img.xz 固件。'));
            return Promise.resolve();
        }
        if (this.uploading) return Promise.resolve();
        this.uploading = true;
        this.showState(this.state);
        var progress = E('progress', {max: 1, value: 0});
        ui.showModal('正在上传', [progress]);
        var format = /\.xz$/i.test(file.name) ? 'img.xz' : 'img';
        return action(['prepare', String(file.size), format]).then(function() {
            // A body callback keeps LuCI request from JSON-encoding the File.
            return request.post(L.env.cgi_base + '/one-kvm-upload', function() { return file; }, {
                timeout: 0,
                headers: {'Content-Type': format === 'img.xz' ? 'application/x-xz' : 'application/octet-stream',
                    'Authorization': 'Bearer ' + rpc.getSessionID()},
                progress: function(ev) { if (ev.total) progress.value = ev.loaded / ev.total; }
            });
        }).then(function(res) {
            var reply = res.json();
            if (reply.error) throw new Error(reply.error);
            ui.hideModal();
            return reply;
        }).then(L.bind(this.showState, this))
            .catch(function(e) { ui.hideModal(); ui.addNotification(null, E('p', {}, e.message)); })
            .finally(L.bind(function() { this.uploading = false; this.showState(this.state); }, this));
    },
    handleCheck: function() {
        this.catalog.textContent = '正在查询版本…';
        return action(['releases']).then(L.bind(function(data) {
            this.versions.replaceChildren(E('option', {value: ''}, '选择固件版本'));
            data.releases.forEach(L.bind(function(release) {
                this.versions.appendChild(E('option', {value: release.manifest}, release.version + (release.kernel ? ' · 内核 ' + release.kernel : '')));
            }, this));
            this.catalog.textContent = data.releases.length ? '找到 ' + data.releases.length + ' 个版本，下载后校验型号和镜像内容。' : '当前型号及通道暂无兼容版本。';
            this.showState(this.state);
        }, this)).catch(L.bind(function(e) { this.catalog.textContent = '查询失败：' + e.message; }, this));
    },
    handleDownload: function() {
        return action(['download', this.versions.value]).then(L.bind(this.showState, this))
            .catch(function(e) { ui.addNotification(null, E('p', {}, e.message)); });
    },
    handleSource: function() {
        var config = this.info.config;
        var url = E('input', {class: 'cbi-input-text', type: 'url', value: config.server_url, placeholder: 'https://firmware.example.com'});
        var channel = E('input', {class: 'cbi-input-text', value: config.channel});
        ui.showModal('固件来源', [E('p', {}, '填写本项目固件网站或 GitHub 仓库地址。'),
            E('p', {}, ['服务器地址', E('br'), url]), E('p', {}, ['发布通道', E('br'), channel]),
            E('div', {class: 'right'}, [E('button', {class: 'btn', click: ui.hideModal}, '取消'), ' ',
                E('button', {class: 'btn cbi-button-action', click: ui.createHandlerFn(this, function() {
                    return action(['source', url.value, channel.value])
                        .then(L.bind(function(info) { this.info = info; this.updateSource(); this.versions.replaceChildren(E('option', {value: ''}, '选择固件版本')); this.catalog.textContent = '来源已保存，可检查更新。'; this.showState(this.state); ui.hideModal(); }, this))
                        .catch(function(e) { ui.addNotification(null, E('p', {}, e.message)); });
                })}, '保存')])]);
    },
    updateSource: function() {
        var config = this.info.config;
        this.sourceText.textContent = config.server_url ?
            ((config.server_url.indexOf('https://github.com/') === 0 ? 'GitHub Releases' : config.server_url) + ' · ' + config.channel) :
            '尚未配置固件来源';
    },
    render: function(data) {
        var state = data[0]; this.info = data[1];
        function row(label, controls, description, id) {
            return E('div', {class: 'cbi-value'}, [
                E('label', {class: 'cbi-value-title', for: id}, label),
                E('div', {class: 'cbi-value-field'}, [
                    E('div', {class: 'one-kvm-upgrade-controls'}, controls),
                    description ? E('div', {class: 'cbi-value-description'}, description) : ''
                ])
            ]);
        }
        this.status = E('span', {role: 'status', 'aria-live': 'polite'});
        this.progress = E('progress', {hidden: '', 'aria-label': '固件升级进度', value: 0, max: 1});
        this.catalog = E('span', {}, this.info.online_configured ? '点击检查更新获取当前设备的可用版本。' : '请先设置固件来源，也可切换到本地上传。');
        this.sourceText = E('span', {class: 'one-kvm-upgrade-source'});
        this.keep = E('input', {id: 'one-kvm-upgrade-keep', type: 'checkbox', checked: 'checked'});
        this.versions = E('select', {id: 'one-kvm-upgrade-version', class: 'cbi-input-select', change: L.bind(function() { this.showState(this.state); }, this)}, E('option', {value: ''}, '选择固件版本'));
        this.check = E('button', {class: 'btn', click: ui.createHandlerFn(this, 'handleCheck')}, '检查更新');
        this.download = E('button', {class: 'btn cbi-button-action', click: ui.createHandlerFn(this, 'handleDownload')}, '下载并校验');
        this.source = E('button', {class: 'btn', click: ui.createHandlerFn(this, 'handleSource')}, '设置来源');
        this.upload = E('button', {class: 'btn cbi-button-action', click: ui.createHandlerFn(this, 'handleUpload')}, '上传固件…');
        this.details = E('button', {class: 'btn', click: L.bind(function() { this.confirmImage(this.state); }, this)}, '查看校验结果');
        var online = E('div', {'data-tab': 'online', 'data-tab-title': '在线更新', 'data-tab-active': 'true'}, [
            row('固件来源', [this.sourceText, this.source]),
            row('可用版本', [this.versions, this.check], this.catalog, 'one-kvm-upgrade-version'),
            row('操作', this.download, '下载完成后自动校验镜像，确认后才会开始升级。')
        ]);
        var local = E('div', {'data-tab': 'local', 'data-tab-title': '本地上传', 'data-tab-active': 'false'}, [
            row('固件文件', this.upload, '支持 .img / .img.xz，推荐上传 .img.xz，无需解压。上传后自动校验。')
        ]);
        var tabs = E('div', {class: 'cbi-section-node cbi-section-node-tabbed'}, [online, local]);
        var content = E('div', {class: 'cbi-map one-kvm-upgrade'}, [
            E('style', {},
                '.one-kvm-upgrade .cbi-value{padding:0 1.5rem;margin:0 0 1.25rem}' +
                '.one-kvm-upgrade .cbi-value-title{width:12rem}' +
                '.one-kvm-upgrade .cbi-value-field{min-width:0}' +
                '.one-kvm-upgrade [data-tab-title]{box-shadow:none;margin:0;padding:1.25rem 0 0}' +
                '.one-kvm-upgrade [data-tab-active="false"]{display:none}' +
                '.one-kvm-upgrade-controls{display:flex;align-items:center;flex-wrap:wrap;gap:.5rem;min-width:0}' +
                '.one-kvm-upgrade-keep{display:inline-flex;align-items:center;gap:.5rem}' +
                '.one-kvm-upgrade-keep>input[type="checkbox"]{position:static;margin:0;flex-shrink:0}' +
                '.one-kvm-upgrade .cbi-input-select{max-width:100%;min-width:0;width:26rem}' +
                '.one-kvm-upgrade .cbi-value-description{margin-top:.5rem;line-height:1.6}' +
                '.one-kvm-upgrade-source{overflow-wrap:anywhere}' +
                '.one-kvm-upgrade-summary{display:flex;flex-wrap:wrap;gap:.5rem 1.5rem;padding:.5rem 0 0}' +
                '.one-kvm-upgrade-status{border-top:1px solid rgba(0,0,0,.05);padding-top:1.25rem}' +
                '.one-kvm-upgrade progress{width:100%;max-width:26rem;height:.5rem;accent-color:var(--primary,#5e72e4)}' +
                '@media(max-width:600px){.one-kvm-upgrade .cbi-value{padding:0 1rem}.one-kvm-upgrade .cbi-value-title{float:none;display:block;width:auto;margin-bottom:.5rem}.one-kvm-upgrade .cbi-input-select{width:100%}}'),
            E('h2', {}, '固件升级'),
            E('div', {class: 'cbi-map-descr'}, [
                E('p', {}, '下载或上传固件，校验后确认升级。'),
                E('div', {class: 'one-kvm-upgrade-summary'}, [
                    E('span', {}, '设备：' + (this.info.device === 'n1' ? '斐讯 N1' : this.info.device)),
                    E('span', {}, '当前版本：' + this.info.version),
                    E('span', {}, '内核：' + this.info.kernel)
                ])
            ]),
            E('div', {class: 'cbi-section'}, [
                E('h3', {}, '升级固件'), tabs,
                row('保留配置', E('label', {class: 'one-kvm-upgrade-keep', for: 'one-kvm-upgrade-keep'}, [this.keep, ' 保留网络与系统配置']),
                    '共享数据、SSH 密码和主机密钥将保留。'),
                E('div', {class: 'one-kvm-upgrade-status'}, [
                    row('升级状态', [this.status, this.details],
                        E('div', {}, [this.progress, E('div', {}, '校验通过后可查看结果并确认升级，升级完成后设备会重启。')]))
                ])
            ])
        ]);
        this.updateSource();
        ui.tabs.initTabGroup([online, local]);
        this.showState(state);
        poll.add(L.bind(function() { return action(['status']).then(L.bind(this.showState, this)); }, this), 3);
        return content;
    },
    handleSave: null, handleSaveApply: null, handleReset: null
});

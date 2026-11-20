# 固件发布网站

独立的静态固件发布工具，提供版本列表、下载和设备查询目录。Python 仅用于发布时生成文件；生产站点由 Nginx / OpenResty 托管，无需常驻应用服务或数据库。整个 `upgrade-server/` 可复制到其他目录或单独作为仓库维护，不读取父项目。

发布命令生成固件、v2 版本 JSON 和 SHA256 文件，也可把生成文件上传到 GitHub Releases。`release_metadata.py` 自带清单校验，与设备 v2 协议一致。许可见 [LICENSE](LICENSE)。

## 发布固件

在本目录运行；示例板级文件用于 N1 发布，实际发布时应使用与构建一致的板级配置。

```sh
python3 publish.py /path/to/固件.img.xz --root data \
  --board board.example.json --version testing-n1-版本号 --channel testing \
  --kernel 6.12.111-ipkvm-release --notes /path/to/更新说明.md
python3 static_catalog.py --root data --nginx-map firmware.maps.conf
cp -a web/. data/
```

同版本不可覆盖；`--version` 必须与镜像内 OS 版本相同。从 One-KVM OS 根目录发布时，可使用 `python3 upgrade-server/publish.py` 和 `--board config/boards/n1.json`；发布数据也可保存在 `output/firmware-site/data`。

## 静态部署

将 `data/` 作为 HTTPS 站点根目录，在 Nginx 的 `http` 配置块内引入生成的 `firmware.maps.conf`，并在对应站点的 `server` 块中加入：

```nginx
location = /.publish.lock { return 404; }
location = /api/v1/releases {
    default_type application/json;
    add_header Cache-Control no-cache;
    try_files $one_kvm_catalog_file =404;
}
```

其余页面和 `/releases/` 文件由 Nginx 静态提供。生成器预先计算七个查询字段的筛选组合；未知型号、通道或不匹配的布局返回空列表。每次发布或撤下版本后，重新生成目录，执行 `nginx -t` 并重载配置。若已有 `map_hash_bucket_size` 设置，应合并为一处配置。

站点关闭目录浏览。线刷版和源码可放在单独下载目录，线刷版不进入普通镜像的在线升级列表。

## 本地预览

`preview.py` 用于本地预览和 HTTP 集成测试，默认只监听回环地址：

```sh
python3 preview.py --root data --port 8090
```

浏览 `http://127.0.0.1:8090/`。预览程序直接读取清单并响应查询，生产站点使用预生成的静态目录。

## API 和文件

`GET /api/v1/releases?device=n1&channel=stable`，也可筛选 `arch`、`platform`、`layout_version`、`layout`、`adapter`。返回按发布时间排列的最多 100 个匹配版本；列表说明最多 1024 字，完整说明在单版本 JSON 中。

固件路径为 `/releases/<型号>/<通道>/<版本>/one-kvm-os_<型号>.img` 或 `.img.xz`。发布工具和设备升级端仅接受这两种格式。

发布后把 HTTPS 域名填入设备 LuCI“固件来源”，或将发布输出中的镜像和同名 JSON 上传至 GitHub Releases。设备下载校验后仍需用户确认；支持 N1、OneCloud 和 OneCloud Pro，各板型使用独立的设备、布局和适配器身份，拒绝交叉安装。网站自身不执行设备刷写。

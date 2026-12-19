## [1.38.2](https://github.com/14790897/handwriting-web/compare/v1.38.1...v1.38.2) (2026-12-19)


### Bug Fixes

* support OpenCV 5 and run CI on Python 3.12 ([#120](https://github.com/14790897/handwriting-web/issues/120)) ([b4e57fa](https://github.com/14790897/handwriting-web/commit/b4e57faad938b04d6b0675db45f2da08f5186a76))

## [1.38.1](https://github.com/14790897/handwriting-web/compare/v1.38.0...v1.38.1) (2026-12-19)


### Bug Fixes

* extract Word table text from text boxes and hidden containers ([#119](https://github.com/14790897/handwriting-web/issues/119)) ([fdb31c0](https://github.com/14790897/handwriting-web/commit/fdb31c0741a397437c0e874c413c3d74dd4213e5))

# [1.38.0](https://github.com/14790897/handwriting-web/compare/v1.37.0...v1.38.0) (2026-11-30)


### Features

* 无背景图且未填宽高时按文字内容自动裁切页面 ([#117](https://github.com/14790897/handwriting-web/issues/117)) ([179ea0b](https://github.com/14790897/handwriting-web/commit/179ea0bcbc11d557f487cc30f135f8ea6f975ea0)), closes [#115](https://github.com/14790897/handwriting-web/issues/115)

# [1.37.0](https://github.com/14790897/handwriting-web/compare/v1.36.0...v1.37.0) (2026-11-29)


### Features

* **webmcp:** expose handwriting generation to AI agents ([#114](https://github.com/14790897/handwriting-web/issues/114)) ([3b3cb07](https://github.com/14790897/handwriting-web/commit/3b3cb071505e12183a763543322bbf3e30898e40))

# [1.36.0](https://github.com/14790897/handwriting-web/compare/v1.35.0...v1.36.0) (2026-11-04)


### Features

* 英文按单词换行，标点不再出现在行首 ([#102](https://github.com/14790897/handwriting-web/issues/102)) ([dc0ad1d](https://github.com/14790897/handwriting-web/commit/dc0ad1dd27c17758b40c04a84abe97b77c2606e3))

# [1.35.0](https://github.com/14790897/handwriting-web/compare/v1.34.4...v1.35.0) (2026-11-02)


### Features

* 支持只导出文字（透明背景 PNG） ([#101](https://github.com/14790897/handwriting-web/issues/101)) ([a199d58](https://github.com/14790897/handwriting-web/commit/a199d5866394da8e5500469abfe3e9a3b44324f9)), closes [#55](https://github.com/14790897/handwriting-web/issues/55)

## [1.34.4](https://github.com/14790897/handwriting-web/compare/v1.34.3...v1.34.4) (2026-10-21)


### Bug Fixes

* 读取 docx 时把表格里的文字也提取出来 ([#100](https://github.com/14790897/handwriting-web/issues/100)) ([240c26a](https://github.com/14790897/handwriting-web/commit/240c26af1cfb571f227bc9288bc4b0bd96639216))

## [1.34.3](https://github.com/14790897/handwriting-web/compare/v1.34.2...v1.34.3) (2026-10-21)


### Bug Fixes

* 识别不到横线时给提示，而不是覆盖用户边距 ([#95](https://github.com/14790897/handwriting-web/issues/95)) ([f38593d](https://github.com/14790897/handwriting-web/commit/f38593d60da26929e5970c14b564461a80acd9ca)), closes [#71](https://github.com/14790897/handwriting-web/issues/71)
* 页数上限统一为 10 页，文案与截断不再各说各话 ([#98](https://github.com/14790897/handwriting-web/issues/98)) ([5b4c861](https://github.com/14790897/handwriting-web/commit/5b4c8619904ad5b1d2d3dfa728ce264304b9e061)), closes [#72](https://github.com/14790897/handwriting-web/issues/72) [#72](https://github.com/14790897/handwriting-web/issues/72) [#72](https://github.com/14790897/handwriting-web/issues/72)

## [1.34.2](https://github.com/14790897/handwriting-web/compare/v1.34.1...v1.34.2) (2026-10-21)


### Bug Fixes

* 业务错误标记为 failed，前端能看到失败原因 ([#96](https://github.com/14790897/handwriting-web/issues/96)) ([e9eb645](https://github.com/14790897/handwriting-web/commit/e9eb645b82e225da072791017b9001e6d698dd4e)), closes [#70](https://github.com/14790897/handwriting-web/issues/70)

## [1.34.1](https://github.com/14790897/handwriting-web/compare/v1.34.0...v1.34.1) (2026-10-15)


### Bug Fixes

* tell users where the downloaded file was saved ([#97](https://github.com/14790897/handwriting-web/issues/97)) ([8946e51](https://github.com/14790897/handwriting-web/commit/8946e5172bc856eae6bfd51ba9f55a1cc065d091))

# [1.34.0](https://github.com/14790897/handwriting-web/compare/v1.33.1...v1.34.0) (2026-10-03)


### Features

* make the three workspace columns resizable and remembered ([#91](https://github.com/14790897/handwriting-web/issues/91)) ([316e1d8](https://github.com/14790897/handwriting-web/commit/316e1d8a81683b2bbe5bd4f16a3ca93ed2dc9da7)), closes [#c8d4e3](https://github.com/14790897/handwriting-web/issues/c8d4e3) [#9db3](https://github.com/14790897/handwriting-web/issues/9db3)

## [1.33.1](https://github.com/14790897/handwriting-web/compare/v1.33.0...v1.33.1) (2026-10-03)


### Bug Fixes

* **backend:** 钉住 opencv-python<5 修复识别接口 500，并补齐三处测试空白 ([#85](https://github.com/14790897/handwriting-web/issues/85)) ([ee8075b](https://github.com/14790897/handwriting-web/commit/ee8075b62a2080e7e9164a4f34780dc00a9f44f3))

# [1.33.0](https://github.com/14790897/handwriting-web/compare/v1.32.3...v1.33.0) (2026-10-03)


### Features

* **desktop:** 增加 macOS 打包（arm64、未签名） ([#88](https://github.com/14790897/handwriting-web/issues/88)) ([1a85571](https://github.com/14790897/handwriting-web/commit/1a85571442797a32532b307781e5d6db8cc94b39))

## [1.32.3](https://github.com/14790897/handwriting-web/compare/v1.32.2...v1.32.3) (2026-10-03)


### Bug Fixes

* **desktop:** 桌面版图标改用站点图标，并把重模块移出启动路径 ([#84](https://github.com/14790897/handwriting-web/issues/84)) ([4e05cfb](https://github.com/14790897/handwriting-web/commit/4e05cfbcb8c7400ba9c6d937f3dd3dd6c7b399e5))

## [1.32.2](https://github.com/14790897/handwriting-web/compare/v1.32.1...v1.32.2) (2026-09-29)


### Performance Improvements

* reduce first-screen load time by deferring non-critical startup work ([#63](https://github.com/14790897/handwriting-web/issues/63)) ([2cedc37](https://github.com/14790897/handwriting-web/commit/2cedc370152b240df8b955938d771f7531c3d1ac))

## [1.32.1](https://github.com/14790897/handwriting-web/compare/v1.32.0...v1.32.1) (2026-09-29)


### Bug Fixes

* **desktop:** 构建脚本里的 Python 输出强制走 UTF-8，修发版构建失败 ([#79](https://github.com/14790897/handwriting-web/issues/79)) ([739803b](https://github.com/14790897/handwriting-web/commit/739803b5cfe6bc8db862a057d64eb80134894d0e))

# [1.32.0](https://github.com/14790897/handwriting-web/compare/v1.31.0...v1.32.0) (2026-09-29)


### Features

* add a Windows desktop build (Electron shell + packaged backend) ([#78](https://github.com/14790897/handwriting-web/issues/78)) ([1c01574](https://github.com/14790897/handwriting-web/commit/1c01574cab75e94cc5797591f278b6cf010379c6))

# [1.31.0](https://github.com/14790897/handwriting-web/compare/v1.30.1...v1.31.0) (2026-09-29)


### Features

* restructure home page into a top action bar and three columns ([#77](https://github.com/14790897/handwriting-web/issues/77)) ([890eb98](https://github.com/14790897/handwriting-web/commit/890eb985c3e7a59db4cc4bd782604e394a9192ce)), closes [#0056b3](https://github.com/14790897/handwriting-web/issues/0056b3) [#003d73](https://github.com/14790897/handwriting-web/issues/003d73)

## [1.30.1](https://github.com/14790897/handwriting-web/compare/v1.30.0...v1.30.1) (2026-09-29)


### Performance Improvements

* shrink PDF exports by lowering the embedded JPEG quality ([#61](https://github.com/14790897/handwriting-web/issues/61)) ([45c9f9e](https://github.com/14790897/handwriting-web/commit/45c9f9e77ab3d3bc5fb1821f7754b00ca70fb833))

# [1.30.0](https://github.com/14790897/handwriting-web/compare/v1.29.0...v1.30.0) (2026-09-29)


### Features

* add one-click Chinese letter formatting ([#67](https://github.com/14790897/handwriting-web/issues/67)) ([f41b350](https://github.com/14790897/handwriting-web/commit/f41b350ca7be56c5f4595509058e3980a363c611)), closes [#007](https://github.com/14790897/handwriting-web/issues/007) [#0056b3](https://github.com/14790897/handwriting-web/issues/0056b3) [#003d73](https://github.com/14790897/handwriting-web/issues/003d73)

# [1.29.0](https://github.com/14790897/handwriting-web/compare/v1.28.0...v1.29.0) (2026-07-28)


### Features

* add a persistent built-in letter preset ([#68](https://github.com/14790897/handwriting-web/issues/68)) ([af7f063](https://github.com/14790897/handwriting-web/commit/af7f063b37b43f2116e646a6a2e5e0ff6ce8f78d))

# [1.28.0](https://github.com/14790897/handwriting-web/compare/v1.27.2...v1.28.0) (2026-07-28)


### Features

* add manual page breaks and right-aligned lines ([#66](https://github.com/14790897/handwriting-web/issues/66)) ([3bcc098](https://github.com/14790897/handwriting-web/commit/3bcc098e770efb30a7b756ce29c2192983f7e3b0))

## [1.27.2](https://github.com/14790897/handwriting-web/compare/v1.27.1...v1.27.2) (2026-07-27)


### Bug Fixes

* remember full preview preference ([#65](https://github.com/14790897/handwriting-web/issues/65)) ([90b79dd](https://github.com/14790897/handwriting-web/commit/90b79dd89a69eaf2d96332a5aa06ad9dd5c495ea))

## [1.27.1](https://github.com/14790897/handwriting-web/compare/v1.27.0...v1.27.1) (2026-07-27)


### Bug Fixes

* prevent closing punctuation from starting a line ([#64](https://github.com/14790897/handwriting-web/issues/64)) ([0aaff84](https://github.com/14790897/handwriting-web/commit/0aaff84fecc6904a5d0c5acc96615e8a249cf0bd))

# [1.27.0](https://github.com/14790897/handwriting-web/compare/v1.26.0...v1.27.0) (2026-05-30)


### Features

* add SW update prompt and optimize caching strategy ([6a0feab](https://github.com/14790897/handwriting-web/commit/6a0feab456d1c7e53d37b4e9925a6619b16b22ec))

# [1.26.0](https://github.com/14790897/handwriting-web/compare/v1.25.2...v1.26.0) (2026-04-25)


### Features

* integrate PWA support with Workbox and remove legacy service worker ([fc83a58](https://github.com/14790897/handwriting-web/commit/fc83a58261337622e558a33818e5877401381414))

## [1.25.2](https://github.com/14790897/handwriting-web/compare/v1.25.1...v1.25.2) (2026-04-24)


### Bug Fixes

* update URLs to point to the new domain for the handwriting generation site ([e761196](https://github.com/14790897/handwriting-web/commit/e7611969ec86a0bbf86c2ec2c15ea37cb9814634))

## [1.25.1](https://github.com/14790897/handwriting-web/compare/v1.25.0...v1.25.1) (2026-04-22)


### Bug Fixes

* ensure SPA entry file is not cached for latest resource indexing ([9c7e02e](https://github.com/14790897/handwriting-web/commit/9c7e02e46cafc16ead85219233155db927309210))

# [1.25.0](https://github.com/14790897/handwriting-web/compare/v1.24.0...v1.25.0) (2026-04-22)


### Features

* add axios-retry for automatic request retries on network errors ([6298968](https://github.com/14790897/handwriting-web/commit/6298968593935f8a0fbdc81524893e5e18fef214))

# [1.24.0](https://github.com/14790897/handwriting-web/compare/v1.23.0...v1.24.0) (2026-04-21)


### Features

* add conditional rendering for preview header based on image availability ([fc83555](https://github.com/14790897/handwriting-web/commit/fc83555ddac9068019568d458756b55107cd6ab9))

# [1.23.0](https://github.com/14790897/handwriting-web/compare/v1.22.0...v1.23.0) (2026-04-21)


### Features

* replace alert messages with Swal toast notifications for improved user experience ([23f3427](https://github.com/14790897/handwriting-web/commit/23f34279cf0f0329ba45a2d328a9e31f0e69a7a5))

# [1.22.0](https://github.com/14790897/handwriting-web/compare/v1.21.1...v1.22.0) (2026-04-21)


### Features

* add BookSplash component with splash animation and user interaction ([2aebc96](https://github.com/14790897/handwriting-web/commit/2aebc966f12fe168c56207fe67dc6e88d226ed9f))

## [1.21.1](https://github.com/14790897/handwriting-web/compare/v1.21.0...v1.21.1) (2026-04-18)


### Bug Fixes

* 类型判断错误，导致图片参数无法识别 ([1b35ce8](https://github.com/14790897/handwriting-web/commit/1b35ce8498178cae25e090dde01d88a24a15e86b))

# [1.21.0](https://github.com/14790897/handwriting-web/compare/v1.20.4...v1.21.0) (2026-04-18)


### Features

* add custom 422 error response for improved field validation feedback ([7e073d3](https://github.com/14790897/handwriting-web/commit/7e073d31c51184890e82691effda2ccbde31c4de))

## [1.20.4](https://github.com/14790897/handwriting-web/compare/v1.20.3...v1.20.4) (2026-04-18)


### Bug Fixes

* sw 有网 → 用最新代码，同时写入缓存 → 离线 → 用缓存兜底 , 解决了更新后用户无法使用新页面的问题 ([5368cd4](https://github.com/14790897/handwriting-web/commit/5368cd489805cc512518da26e92ab1c9458eea50))

## [1.20.3](https://github.com/14790897/handwriting-web/compare/v1.20.2...v1.20.3) (2026-04-17)


### Bug Fixes

* enhance PWA install prompt handling to remember user dismissal ([17a100f](https://github.com/14790897/handwriting-web/commit/17a100f9f3dac991256c75448ff996177c4a75d1))

## [1.20.2](https://github.com/14790897/handwriting-web/compare/v1.20.1...v1.20.2) (2026-04-17)


### Bug Fixes

* update Sentry integration to remove middleware type specification ([ad9dc1a](https://github.com/14790897/handwriting-web/commit/ad9dc1afdb1be11082b5c3a8382e9150412dbf4b))

## [1.20.1](https://github.com/14790897/handwriting-web/compare/v1.20.0...v1.20.1) (2026-04-17)


### Bug Fixes

* update Sentry integration to use ASGI middleware type ([8ab319f](https://github.com/14790897/handwriting-web/commit/8ab319f74403de08301943dcd0fcb633a433a731))

# [1.20.0](https://github.com/14790897/handwriting-web/compare/v1.19.0...v1.20.0) (2026-04-17)


### Features

* refactor GenerateHandwritingParams and add form dependency generator ([20991ad](https://github.com/14790897/handwriting-web/commit/20991ad8975f6915f6b744115b19d951cc5a09e6))

# [1.19.0](https://github.com/14790897/handwriting-web/compare/v1.18.4...v1.19.0) (2026-04-17)


### Bug Fixes

* use run_in_threadpool for handwrite and generate_pdf to improve concurrency ([26ab988](https://github.com/14790897/handwriting-web/commit/26ab988475be0caab17182c74e92e02b378a45d9))
* 格式验证错误 ([96ab634](https://github.com/14790897/handwriting-web/commit/96ab634811267223303914aa7ee988e74e836bca))


### Features

* add queue management for handwriting generation with active task count and user feedback and semaphore ([f93ee91](https://github.com/14790897/handwriting-web/commit/f93ee91e2f8f4d47a12debecfc4ea14be6dc45b4))
* implement SQLite task storage for cross-process task management ([f02e50b](https://github.com/14790897/handwriting-web/commit/f02e50b11177cae5de075a565d4aa04b862b138b))
* implement task management for handwriting generation with WebSocket support ([b4a8259](https://github.com/14790897/handwriting-web/commit/b4a82591ec4493becb1efa93308a22482cd8f618))

## [1.18.4](https://github.com/14790897/handwriting-web/compare/v1.18.3...v1.18.4) (2026-03-11)


### Bug Fixes

* Failed to execute 'put' on 'Cache': Request method 'POST' is unsupported ([6dbbf73](https://github.com/14790897/handwriting-web/commit/6dbbf732e6f7fbfc518641a95f64432428c5ee2a))

## [1.18.3](https://github.com/14790897/handwriting-web/compare/v1.18.2...v1.18.3) (2026-02-09)


### Bug Fixes

* clean up temp directory PDF files ([1a48070](https://github.com/14790897/handwriting-web/commit/1a4807081e85488a02dfad66388d2302015c1d73)), closes [#56](https://github.com/14790897/handwriting-web/issues/56)

## [1.18.2](https://github.com/14790897/handwriting-web/compare/v1.18.1...v1.18.2) (2025-12-26)


### Bug Fixes

* update exposed port from 5000 to 5005 in Dockerfile ([e07b8c7](https://github.com/14790897/handwriting-web/commit/e07b8c7a13cfdad97c577327685fdc1d54538e1a))

## [1.18.1](https://github.com/14790897/handwriting-web/compare/v1.18.0...v1.18.1) (2025-12-26)


### Bug Fixes

* update gunicorn binding port from 5000 to 5005 in Dockerfile ([c55a7c0](https://github.com/14790897/handwriting-web/commit/c55a7c029d5ebca53f264d39deae6cfe3859bee7))

# [1.18.0](https://github.com/14790897/handwriting-web/compare/v1.17.1...v1.18.0) (2025-12-26)


### Features

* add multi-platform support for frontend Docker images in GitHub Actions workflow ([dadcc22](https://github.com/14790897/handwriting-web/commit/dadcc2208d605d316807e7bb64140250c58754f5))

## [1.17.1](https://github.com/14790897/handwriting-web/compare/v1.17.0...v1.17.1) (2025-12-26)


### Bug Fixes

* update backend port to 5005 in app.py, docker-compose.yml, and nginx.conf ([a9bf448](https://github.com/14790897/handwriting-web/commit/a9bf4488d8e30db5b36140f229686c4e1d7ef60c))

# [1.17.0](https://github.com/14790897/handwriting-web/compare/v1.16.0...v1.17.0) (2025-12-26)


### Features

* sync font assets and update docker-compose configuration ([535170d](https://github.com/14790897/handwriting-web/commit/535170deb0c4c5270d4bfd7d0df2b62e29dfba68))

# [1.16.0](https://github.com/14790897/handwriting-web/compare/v1.15.2...v1.16.0) (2025-12-26)


### Features

* chatwoot客服 ([26f23cf](https://github.com/14790897/handwriting-web/commit/26f23cf06019a91ed894ea1d6549864f86af2bc2))

## [1.15.2](https://github.com/14790897/handwriting-web/compare/v1.15.1...v1.15.2) (2025-12-26)


### Bug Fixes

* 将字体文件直接放入后端镜像 ([4bfe2c1](https://github.com/14790897/handwriting-web/commit/4bfe2c1a068d8aa92a5fe9620635552f17be9b55))

## [1.15.1](https://github.com/14790897/handwriting-web/compare/v1.15.0...v1.15.1) (2025-12-26)


### Bug Fixes

* update backend port mappings in docker-compose and nginx configuration ([c9864cd](https://github.com/14790897/handwriting-web/commit/c9864cd00b912324b9817b21685582cb93dabd76))

# [1.15.0](https://github.com/14790897/handwriting-web/compare/v1.14.0...v1.15.0) (2025-12-26)


### Features

* add full preview toggle for development environment in HomeView ([bc4afd4](https://github.com/14790897/handwriting-web/commit/bc4afd45ded75fd201565e97ac0e59db15aff414))

# [1.14.0](https://github.com/14790897/handwriting-web/compare/v1.13.4...v1.14.0) (2025-12-26)


### Features

* add environment-based preview mode ([813406f](https://github.com/14790897/handwriting-web/commit/813406fbbb2bb0bffb2441b48be9f7f886936127))
* implement multi-page preview and update backend port to 5001 ([bc54039](https://github.com/14790897/handwriting-web/commit/bc540393298f863c6cb4e9265933528c03cddad5))
* 实现多页预览模式并优化环境配置 ([1d494fb](https://github.com/14790897/handwriting-web/commit/1d494fbe6c6a843d575df33a9cc2fb355be1b640))

## [1.13.4](https://github.com/14790897/handwriting-web/compare/v1.13.3...v1.13.4) (2025-12-09)


### Bug Fixes

* 下载pandoc ([90a3f31](https://github.com/14790897/handwriting-web/commit/90a3f31f869ceca74e9ab76065b320625bc502fe))

## [1.13.3](https://github.com/14790897/handwriting-web/compare/v1.13.2...v1.13.3) (2025-12-09)


### Bug Fixes

* install pandoc ([e6497c3](https://github.com/14790897/handwriting-web/commit/e6497c33078d39d7f16373d3a52dcc1a511a7a27))

## [1.13.2](https://github.com/14790897/handwriting-web/compare/v1.13.1...v1.13.2) (2025-12-05)


### Bug Fixes

* 镜像过时 ([91bd115](https://github.com/14790897/handwriting-web/commit/91bd1156f151e2a934c4809fddb7790cedd203cf))

## [1.13.1](https://github.com/14790897/handwriting-web/compare/v1.13.0...v1.13.1) (2025-09-18)


### Bug Fixes

* seo ([106dd90](https://github.com/14790897/handwriting-web/commit/106dd908fd613f6fde2a1b06271456c89174bd1e))

# [1.13.0](https://github.com/14790897/handwriting-web/compare/v1.12.0...v1.13.0) (2025-07-12)


### Features

* text统一命名 ([0b92dc2](https://github.com/14790897/handwriting-web/commit/0b92dc25684aec61b1023716b7d67df21da5a20c))

# [1.12.0](https://github.com/14790897/handwriting-web/compare/v1.11.1...v1.12.0) (2025-07-12)


### Features

* 一键启动tasks.json ([bedde2b](https://github.com/14790897/handwriting-web/commit/bedde2b7e2a3fa6f19e92d06a7d604134ab415de))

## [1.11.1](https://github.com/14790897/handwriting-web/compare/v1.11.0...v1.11.1) (2025-07-08)


### Bug Fixes

* 响应式 ([caed098](https://github.com/14790897/handwriting-web/commit/caed09833a3ea65d102f01b70e04b34977116676))

# [1.11.0](https://github.com/14790897/handwriting-web/compare/v1.10.3...v1.11.0) (2025-07-08)


### Features

* cooldown ([04884d2](https://github.com/14790897/handwriting-web/commit/04884d2eba610d48ee6475c9c2d7fb2daf81fa24))

## [1.10.3](https://github.com/14790897/handwriting-web/compare/v1.10.2...v1.10.3) (2025-07-08)


### Bug Fixes

* rm zip ([ee944c8](https://github.com/14790897/handwriting-web/commit/ee944c8c207ec95a65fa198157df099c8ae9a5af))

## [1.10.2](https://github.com/14790897/handwriting-web/compare/v1.10.1...v1.10.2) (2025-07-08)


### Bug Fixes

* 截断 ([054003f](https://github.com/14790897/handwriting-web/commit/054003f93729dedb63f115ab5341b3e0e425ff0e))

## [1.10.1](https://github.com/14790897/handwriting-web/compare/v1.10.0...v1.10.1) (2025-07-08)


### Bug Fixes

* 后端清理文件失败 ([7b97483](https://github.com/14790897/handwriting-web/commit/7b97483a11aa42b45a2fa8abe2c3c150ec5f7569))

# [1.10.0](https://github.com/14790897/handwriting-web/compare/v1.9.0...v1.10.0) (2025-07-08)


### Features

* 主站最多一次十页 ([25bad47](https://github.com/14790897/handwriting-web/commit/25bad4771f53b4960c789eb40e85a5cce8a218cf))

# [1.9.0](https://github.com/14790897/handwriting-web/compare/v1.8.0...v1.9.0) (2025-07-08)


### Features

* pwa ([cfe12ad](https://github.com/14790897/handwriting-web/commit/cfe12ad0215ea1eb3c33564d30c7974edb4cbb66))

# [1.8.0](https://github.com/14790897/handwriting-web/compare/v1.7.2...v1.8.0) (2025-07-08)


### Features

* icon manifest ([d96989e](https://github.com/14790897/handwriting-web/commit/d96989e649e0a7524ae9d3d8fa3045c4486bd1c6))

## [1.7.2](https://github.com/14790897/handwriting-web/compare/v1.7.1...v1.7.2) (2025-07-07)


### Bug Fixes

* 容器目录挂载 ([7921a79](https://github.com/14790897/handwriting-web/commit/7921a793ff6fed75a1d924f956035a2e6d810bf7))

## [1.7.1](https://github.com/14790897/handwriting-web/compare/v1.7.0...v1.7.1) (2025-07-07)


### Bug Fixes

* 404 not found because nginx rule ([a95d3af](https://github.com/14790897/handwriting-web/commit/a95d3afb9a559c5d23be06abc28dddbd03e25042))

# [1.7.0](https://github.com/14790897/handwriting-web/compare/v1.6.0...v1.7.0) (2025-06-19)


### Features

* seo ([1018480](https://github.com/14790897/handwriting-web/commit/1018480968dcebbb1461b2f4121473549ea26564))

# [1.6.0](https://github.com/14790897/handwriting-web/compare/v1.5.3...v1.6.0) (2025-05-27)


### Features

* 增加arm平台构建 ([5012446](https://github.com/14790897/handwriting-web/commit/50124467831188cb5b116230de1347dabf17fcfe))

## [1.5.3](https://github.com/14790897/handwriting-web/compare/v1.5.2...v1.5.3) (2025-05-27)


### Bug Fixes

* pdf图片大小应该为原图格式 ([e28383d](https://github.com/14790897/handwriting-web/commit/e28383d411a254fccfdfd434ed1a1aa7c440e181))

## [1.5.2](https://github.com/14790897/handwriting-web/compare/v1.5.1...v1.5.2) (2025-02-19)


### Bug Fixes

* 防止邮件重复发送，以及提示免费 ([3dad59c](https://github.com/14790897/handwriting-web/commit/3dad59cfb5697610bb26c9f256d4c4eea5f62343))

## [1.5.1](https://github.com/14790897/handwriting-web/compare/v1.5.0...v1.5.1) (2025-02-15)


### Bug Fixes

* 重置时不清空text ([c7aac8b](https://github.com/14790897/handwriting-web/commit/c7aac8bbdd2e9097525aac480a94348c7f40c668))

# [1.5.0](https://github.com/14790897/handwriting-web/compare/v1.4.0...v1.5.0) (2025-02-14)


### Bug Fixes

*  反馈邮件发送地址 ([e2f906d](https://github.com/14790897/handwriting-web/commit/e2f906d6e60ed88b22b33cc4d468e858af0abbd7))
* clarity不能有报错才能运行 ([75760a1](https://github.com/14790897/handwriting-web/commit/75760a13e9a8a0d13bcd02cc23d5b8e683361ba1))
* clartity需要两个脚本开启 ([fb78b2e](https://github.com/14790897/handwriting-web/commit/fb78b2ec20d7489d50384e0e7e219cfd66609b1b))
* seo ([8c551f0](https://github.com/14790897/handwriting-web/commit/8c551f0fb959cc95aad92f5a6c23f117f66c4263))
* version update ([80f7ad0](https://github.com/14790897/handwriting-web/commit/80f7ad0f97cd3fb2cc59b845ae24eb06a7e01a41))
* 一个日志格式化错误 ([aee6b20](https://github.com/14790897/handwriting-web/commit/aee6b206402e3795399f0c1e3b3bb9f03bfabca8))
* 不支持doc文件 ([6b0864a](https://github.com/14790897/handwriting-web/commit/6b0864ad0af49e892647a542af95a243aac5de17))
* 依赖冲突 ([325a5b9](https://github.com/14790897/handwriting-web/commit/325a5b92eb6670a1839ffc3fcd4ec88cf1c6d43d))
* 依赖问题 ([84d6d8d](https://github.com/14790897/handwriting-web/commit/84d6d8d9f325ee4f4764fe2014ddbe4c2db3d41e))
* 修复alpha通道问题 ([c8c6f43](https://github.com/14790897/handwriting-web/commit/c8c6f43738e61b47c37662fa5a261b74f997e4dc))
* 完成任务后删除文件还有减少内存消耗 ([2bc6253](https://github.com/14790897/handwriting-web/commit/2bc6253ffe6b09d637a7103199b3bfa3391a3ee8))
* 延长超时时间 ([e6acd5a](https://github.com/14790897/handwriting-web/commit/e6acd5a1373bf5236e7e108f5519ce491b21f654))
* 文件删除冲突 ([8f7cc6a](https://github.com/14790897/handwriting-web/commit/8f7cc6a47d0c75b36fc71983771096315497bea3))
* 生成环境用hash ([52c650f](https://github.com/14790897/handwriting-web/commit/52c650fce13662e37b154d7d43830aa455453393))
* 错误显示 ([bf0080f](https://github.com/14790897/handwriting-web/commit/bf0080fdec4783e7aec8a114725b84e4503dacc5))


### Features

* CPU usage限制，字数限制 ([af9e8e1](https://github.com/14790897/handwriting-web/commit/af9e8e1d3875bbd0c39d5874000e230cf321a876))
* og  tc ([e3a22b9](https://github.com/14790897/handwriting-web/commit/e3a22b9aa6517c972ca2c50c884123f8ac15c994))
* seo ([f25f7a3](https://github.com/14790897/handwriting-web/commit/f25f7a3452dc99b1e2372bb45f40fbb9bdc9643b))
* 取消预览文本长度限制 ([8dea082](https://github.com/14790897/handwriting-web/commit/8dea0828e9fc6b0a949c5ae942b57ab0829f7fc7))
* 增加介绍页面 ([6412fc9](https://github.com/14790897/handwriting-web/commit/6412fc97d19ba5fedf879aac486672d9ef5275e6))
* 增加重置设置按钮 ([4137f91](https://github.com/14790897/handwriting-web/commit/4137f9136c77c3d1215637473f4eb1660ac0efdd))
* 字体大小检查 ([024eefe](https://github.com/14790897/handwriting-web/commit/024eefe241c259665be06926f0a0d08e4b61fa4d))
* 对上传的图像去除第四通道 ([fea1846](https://github.com/14790897/handwriting-web/commit/fea1846ffe4ecc05c9fca0f8dc08158bab74dd58))
* 文件读取报错处理 ([8c25b53](https://github.com/14790897/handwriting-web/commit/8c25b53adec5f90b71ea5811322a08d907d1eb54))
* 读取docx文件时保留原始格式 ([90fe128](https://github.com/14790897/handwriting-web/commit/90fe128f86d5b80c5cf79b57aeca4527eb39218d))

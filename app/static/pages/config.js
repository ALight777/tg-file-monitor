const _cfgBootNode = document.getElementById('configPageBootData');
const CFG_BOOT = _cfgBootNode ? JSON.parse(_cfgBootNode.textContent || '{}') : {};

                    (function () {
                        var toggle = document.getElementById('guangya_paste_toggle');
                        var panel = document.getElementById('guangya_paste_panel');
                        var input = document.getElementById('guangya_paste_input');
                        var apply = document.getElementById('guangya_paste_apply');
                        var at = document.getElementById('guangya_access_token');
                        var rt = document.getElementById('guangya_refresh_token');
                        if (!toggle || !panel || !input || !apply || !at || !rt) return;
                        toggle.addEventListener('click', function () { panel.classList.toggle('d-none'); });
                        function pick(obj, res) {
                            if (!obj || typeof obj !== 'object') return;
                            if (!res.at) res.at = obj.access_token || obj.accessToken || obj.token || '';
                            if (!res.rt) res.rt = obj.refresh_token || obj.refreshToken || '';
                            for (var k in obj) { if (!res.at || !res.rt) pick(obj[k], res); }
                        }
                        apply.addEventListener('click', function () {
                            var raw = (input.value || '').trim();
                            if (!raw) { alert('先粘贴内容再解析'); return; }
                            var res = { at: '', rt: '' };
                            try { pick(JSON.parse(raw), res); } catch (e) {}
                            if (!res.at || !res.rt) {
                                var lines = raw.split(/\r?\n/);
                                for (var i = 0; i < lines.length; i++) {
                                    var m;
                                    m = lines[i].match(/^[^:：]*[Aa]ccess\s*[Tt]oken[^:：]*\s*[:：]\s*(.+)$/);
                                    if (m && !res.at) res.at = m[1].trim();
                                    m = lines[i].match(/^[^:：]*[Rr]efresh\s*[Tt]oken[^:：]*\s*[:：]\s*(.+)$/);
                                    if (m && !res.rt) res.rt = m[1].trim();
                                }
                            }
                            if (!res.at && !res.rt) { alert('没解析出 Token，请确认粘贴的是书签弹窗内容或 credentials JSON'); return; }
                            if (res.at) at.value = res.at;
                            if (res.rt) rt.value = res.rt;
                            input.value = '';
                            panel.classList.add('d-none');
                            alert('已填入，确认无误后点「保存光鸭配置」');
                        });
                    })();

    let currentInputId = '';
    let currentBrowsePath = '';
    let selectedDirectory = '';

    // Initialize Bootstrap Modal only when DOM is ready
    let dirBrowserModalInstance;
    let restrictedEditorModalInstance;
    let settingsSectionModalInstance;
    let currentSettingsSectionState = null;
    const settingsSectionModalTitles = {
        '#section-services': '扩展服务',
        '#section-bot': 'Bot Token'
    };

    function updateSelfServiceCompactVisibility() {
        const publicEnabledInput = document.getElementById('self_service_public_enabled');
        const publicOptions = document.getElementById('selfServicePublicOptions');
        const rateLimitEnabledInput = document.getElementById('self_service_public_rate_limit_enabled');
        const rateLimitFields = document.getElementById('selfServicePublicRateLimitFields');

        const publicEnabled = !!(publicEnabledInput && publicEnabledInput.checked);
        const rateEnabled = !!(rateLimitEnabledInput && rateLimitEnabledInput.checked);

        if (publicOptions) {
            publicOptions.style.display = publicEnabled ? '' : 'none';
        }
        if (rateLimitFields) {
            rateLimitFields.style.display = (publicEnabled && rateEnabled) ? '' : 'none';
        }
    }

    function bindSelfServiceCompactEvents() {
        const publicEnabledInput = document.getElementById('self_service_public_enabled');
        const rateLimitEnabledInput = document.getElementById('self_service_public_rate_limit_enabled');
        if (publicEnabledInput && !publicEnabledInput.dataset.compactBound) {
            publicEnabledInput.addEventListener('change', updateSelfServiceCompactVisibility);
            publicEnabledInput.dataset.compactBound = '1';
        }
        if (rateLimitEnabledInput && !rateLimitEnabledInput.dataset.compactBound) {
            rateLimitEnabledInput.addEventListener('change', updateSelfServiceCompactVisibility);
            rateLimitEnabledInput.dataset.compactBound = '1';
        }
        updateSelfServiceCompactVisibility();
    }

    document.addEventListener('DOMContentLoaded', function () {
        var dirBrowserModalEl = document.getElementById('dirBrowserModal');
        if (dirBrowserModalEl) {
            dirBrowserModalInstance = new bootstrap.Modal(dirBrowserModalEl);
        }
        const restrictedEditorModalEl = document.getElementById('restrictedEditorModal');
        const editorSection = document.getElementById('section-editor');
        const editorCard = editorSection ? editorSection.querySelector('.card') : null;
        const editorModalBody = document.getElementById('restrictedEditorModalBody');
        if (restrictedEditorModalEl) {
            restrictedEditorModalInstance = new bootstrap.Modal(restrictedEditorModalEl);
            if (editorCard && editorModalBody && !editorModalBody.contains(editorCard)) {
                editorModalBody.appendChild(editorCard);
            }
            restrictedEditorModalEl.addEventListener('hidden.bs.modal', function () {
                cancelEdit(true);
            });
        }
        const settingsSectionModalEl = document.getElementById('settingsSectionModal');
        if (settingsSectionModalEl) {
            settingsSectionModalInstance = new bootstrap.Modal(settingsSectionModalEl);
            settingsSectionModalEl.addEventListener('hidden.bs.modal', function () {
                restoreSettingsSectionModal();
            });
        }
        bindSelfServiceCompactEvents();
    });

    // Ensure these elements are accessed after DOM is ready
    const dirTree = document.getElementById('dirTree');
    const selectedDirDisplay = document.getElementById('selectedDirDisplay');
    const selectDirBtn = document.getElementById('selectDirBtn');

    function openDirBrowser(inputId) {
        currentInputId = inputId;
        // Start browsing from the current value of the input field, or default if empty
        currentBrowsePath = document.getElementById(inputId).value || (CFG_BOOT.allowedBrowsePath || '/');
        loadDirectory(currentBrowsePath);
        if (dirBrowserModalInstance) dirBrowserModalInstance.show();
    }

    async function loadDirectory(path) {
        currentBrowsePath = path;
        selectedDirectory = path; // Initially select the path we're browsing
        if (selectedDirDisplay) selectedDirDisplay.textContent = `当前选择: ${selectedDirectory}`;

        if (dirTree) dirTree.innerHTML = '<div class="text-center p-3">加载中...</div>';

        try {
            const response = await fetch('/api/browse_dir', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({ path: path })
            });
            const data = await response.json();

            if (response.ok) {
                if (dirTree) {
                    dirTree.innerHTML = '';
                    // Add current path as selectable option
                    const currentPathItem = document.createElement('a');
                    currentPathItem.href = '#';
                    currentPathItem.classList.add('list-group-item', 'list-group-item-action');
                    if (selectedDirectory === path) currentPathItem.classList.add('active'); // Highlight if current
                    currentPathItem.innerHTML = `<i class="bi bi-folder-check me-2"></i>(当前目录) ${path}`; // Use a checkmark for current dir
                    currentPathItem.onclick = (e) => {
                        e.preventDefault();
                        selectedDirectory = path;
                        selectedDirDisplay.textContent = `当前选择: ${selectedDirectory}`;
                        dirTree.querySelectorAll('.list-group-item').forEach(item => item.classList.remove('active'));
                        currentPathItem.classList.add('active');
                    };
                    dirTree.appendChild(currentPathItem);

                    // Add parent directory (..)
                    // Use a proper path manipulation for parent directory for cross-OS compatibility
                    const separator = path.includes('/') ? '/' : '\\';
                    const lastSlashIndex = path.lastIndexOf(separator);
                    let parentPath = '';

                    if (lastSlashIndex === 0) {
                        parentPath = separator; // Parent of /app is /
                    } else if (lastSlashIndex > 0) {
                        parentPath = path.substring(0, lastSlashIndex);
                    }

                    // Only show parent link if we are not at the root and parentPath is valid
                    // Note: path !== separator check assumes root is '/' or '\'
                    if (path !== separator && parentPath) {
                        const parentPathItem = document.createElement('a');
                        parentPathItem.href = '#';
                        parentPathItem.classList.add('list-group-item', 'list-group-item-action');
                        parentPathItem.innerHTML = `<i class="bi bi-folder-symlink me-2"></i>.. (上级目录)`;
                        parentPathItem.onclick = (e) => {
                            e.preventDefault();
                            loadDirectory(parentPath);
                        };
                        dirTree.appendChild(parentPathItem);
                    }


                    data.items.forEach(item => {
                        if (item.type === 'dir') { // Only show directories for selection
                            const listItem = document.createElement('a');
                            listItem.href = '#';
                            listItem.classList.add('list-group-item', 'list-group-item-action');
                            listItem.innerHTML = `<i class="bi bi-folder-fill me-2"></i>${item.name}`;
                            listItem.onclick = (e) => {
                                e.preventDefault();
                                loadDirectory(item.path); // Browse deeper
                            };
                            listItem.ondblclick = (e) => { // Double click to select
                                e.preventDefault();
                                selectedDirectory = item.path;
                                if (selectDirBtn) selectDirBtn.click(); // Programmatically click select button
                            };
                            dirTree.appendChild(listItem);
                        }
                    });
                }
            } else {
                if (dirTree) dirTree.innerHTML = `<div class="alert alert-danger">${data.error || '加载目录失败'}</div>`;
            }
        } catch (error) {
            if (dirTree) dirTree.innerHTML = `<div class="alert alert-danger">请求错误: ${error.message}</div>`;
        }
    }

    function updateForwardOnlyHint() {
        const hintEl = document.getElementById('forward_only_hint');
        if (!hintEl) return;

        const keepVideoEl = document.getElementById('keep_video_message');
        const forceForwardEl = document.getElementById('force_forward_all');
        const monitorVideoEl = document.getElementById('monitor_video');
        const monitorPhotoEl = document.getElementById('monitor_photo');
        const monitorAudioEl = document.getElementById('monitor_audio');
        const monitorTextEl = document.getElementById('monitor_text');

        const keepVideo = (keepVideoEl && keepVideoEl.checked) || (forceForwardEl && forceForwardEl.checked);
        const selectedTypes = [];
        if (monitorVideoEl && monitorVideoEl.checked) selectedTypes.push('video');
        if (monitorPhotoEl && monitorPhotoEl.checked) selectedTypes.push('photo');
        if (monitorAudioEl && monitorAudioEl.checked) selectedTypes.push('audio');
        if (monitorTextEl && monitorTextEl.checked) selectedTypes.push('text');

        const showHint = keepVideo && selectedTypes.length === 0;
        hintEl.classList.toggle('d-none', !showHint);
    }

	    function editRestricted(data) {
        // 安全的设置表单值函数
        const safeSetValue = (id, value) => {
            const el = document.getElementById(id);
            if (el) {
                el.value = value || '';
            }
        };

        const safeSetChecked = (id, checked) => {
            const el = document.getElementById(id);
            if (el) {
                el.checked = checked || false;
            }
        };

        // 填充所有表单字段
        safeSetValue('old_restricted_channel_id', data.channel_id);
        safeSetValue('restricted_channel_id', data.channel_id);
        safeSetValue('group_name', data.group_name || '默认分组');
        safeSetValue('channel_name', data.channel_name);
        safeSetValue('download_directory', data.download_directory);
	        safeSetValue('blacklist_keywords', (data.blacklist_keywords || []).join(', '));
	        safeSetValue('whitelist_keywords', (data.whitelist_keywords || []).join(', '));
	        safeSetValue('target_user_ids_restricted', (data.target_user_ids || []).join(', '));
        safeSetChecked('use_drama_library', data.use_drama_library !== false);
        safeSetChecked('guangya_use_message_title_channel', data.guangya_use_message_title !== false);
        safeSetValue('offline_target_cid', data.offline_target_cid || '');
        safeSetValue('share_folder_clean_channel', data.share_folder_clean || '');

        safeSetChecked('download_video', data.download_video);
        safeSetChecked('keep_video_message', data.keep_video_message);
        safeSetChecked('force_forward_all', data.force_forward_all);
        safeSetChecked('convert_hdhive', data.convert_hdhive);

        // 处理下载类型复选框
        const types = data.monitor_types || [];
        safeSetChecked('monitor_video', types.includes('video'));
        safeSetChecked('monitor_photo', types.includes('photo'));
        safeSetChecked('monitor_audio', types.includes('audio'));
        safeSetChecked('monitor_text', types.includes('text'));

        // 更新按钮状态
        const submitBtn = document.getElementById('add_restricted_btn');
        const cancelBtn = document.getElementById('cancel_edit_btn');
        
        if (submitBtn) {
            submitBtn.textContent = '保存修改';
            submitBtn.classList.remove('btn-success');
            submitBtn.classList.add('btn-primary');
        }
        
        if (cancelBtn) {
            cancelBtn.style.display = 'inline-block';
        }

        const channelIdInput = document.getElementById('restricted_channel_id');
        updateForwardOnlyHint();
        openRestrictedEditorModal(false);

        if (channelIdInput) {
            setTimeout(() => {
                channelIdInput.focus();
            }, 220);
        }
    }

    function openRestrictedEditorModal(resetForm = true) {
        if (resetForm) {
            cancelEdit(true);
        }
        if (restrictedEditorModalInstance) {
            restrictedEditorModalInstance.show();
        }
    }

    function restoreSettingsSectionModal() {
        if (!currentSettingsSectionState) {
            return;
        }
        const { element, parent, nextSibling, wasOpen, hadHiddenClass } = currentSettingsSectionState;
        if (nextSibling && nextSibling.parentNode === parent) {
            parent.insertBefore(element, nextSibling);
        } else {
            parent.appendChild(element);
        }
        if (hadHiddenClass) {
            element.classList.add('d-none');
        }
        if (typeof wasOpen === 'boolean') {
            element.open = wasOpen;
        }
        currentSettingsSectionState = null;
    }

    function openSettingsSectionModal(targetSelector) {
        const target = document.querySelector(targetSelector);
        const modalBody = document.getElementById('settingsSectionModalBody');
        const modalTitle = document.getElementById('settingsSectionModalLabel');
        if (!target || !modalBody || !settingsSectionModalInstance) {
            return;
        }

        restoreSettingsSectionModal();
        currentSettingsSectionState = {
            element: target,
            parent: target.parentNode,
            nextSibling: target.nextSibling,
            hadHiddenClass: target.classList.contains('d-none'),
            wasOpen: typeof target.open === 'boolean' ? target.open : undefined
        };

        target.classList.remove('d-none');
        if (typeof target.open === 'boolean') {
            target.open = true;
        }
        modalTitle.textContent = settingsSectionModalTitles[targetSelector] || '配置';
        modalBody.appendChild(target);
        bindSelfServiceCompactEvents();
        settingsSectionModalInstance.show();
    }

    function openServiceSettingsItem(collapseSelector) {
        openSettingsSectionModal('#section-services');
        window.setTimeout(() => {
            const collapseEl = document.querySelector(collapseSelector);
            if (!collapseEl || !window.bootstrap) return;
            window.bootstrap.Collapse.getOrCreateInstance(collapseEl, { toggle: false }).show();
        }, 120);
    }

	    function cancelEdit(keepOpen = false) {
        // 安全的重置函数
        const safeReset = (id) => {
            const el = document.getElementById(id);
            if (el) {
                if (el.type === 'checkbox') {
                    el.checked = false;
                } else {
                    el.value = '';
                }
            }
        };
        // safeSetChecked 是 editRestricted 的局部函数，这里必须用自己的，
        // 否则 ReferenceError 会中断 openRestrictedEditorModal，新增频道弹窗打不开。
        const safeSetChecked = (id, checked) => {
            const el = document.getElementById(id);
            if (el) {
                el.checked = checked || false;
            }
        };

        // 重置所有表单字段
        safeReset('old_restricted_channel_id');
        safeReset('restricted_channel_id');
        safeReset('download_directory');
        safeReset('channel_name');
	        safeReset('blacklist_keywords');
	        safeReset('whitelist_keywords');
	        safeReset('target_user_ids_restricted');
        safeReset('use_drama_library');
        safeSetChecked('use_drama_library', true);
        safeReset('guangya_use_message_title_channel');
        safeSetChecked('guangya_use_message_title_channel', true);
        safeReset('offline_target_cid');
        safeReset('share_folder_clean_channel');
        safeReset('download_video');
        safeReset('keep_video_message');
        safeReset('force_forward_all');
        safeReset('convert_hdhive');

        // 重置分组名称为默认值
        const groupEl = document.getElementById('group_name');
        if (groupEl) {
            groupEl.value = '默认分组';
        }

        // 重置下载类型复选框
        safeReset('monitor_video');
        safeReset('monitor_photo');
        safeReset('monitor_audio');
        safeReset('monitor_text');
        
        // 默认选中视频
        const videoEl = document.getElementById('monitor_video');
        if (videoEl) {
            videoEl.checked = true;
        }

        // 重置按钮状态
        const submitBtn = document.getElementById('add_restricted_btn');
        const cancelBtn = document.getElementById('cancel_edit_btn');
        
        if (submitBtn) {
            submitBtn.textContent = '确认添加监控';
            submitBtn.classList.remove('btn-primary');
            submitBtn.classList.add('btn-success');
        }
        
        if (cancelBtn) {
            cancelBtn.style.display = 'none';
        }

        updateForwardOnlyHint();

        if (!keepOpen && restrictedEditorModalInstance) {
            restrictedEditorModalInstance.hide();
        }
    }

    // Initialize Sortable for group drag-and-drop
    document.addEventListener('DOMContentLoaded', function () {
        const groupContainer = document.getElementById('channelAccordion');
        if (groupContainer) {
            new Sortable(groupContainer, {
                animation: 150,
                handle: '.group-drag-handle',
                ghostClass: 'sortable-ghost',
                onEnd: function (evt) {
                    // Get new order of groups
                    const groups = [];
                    document.querySelectorAll('#channelAccordion .accordion-item').forEach(item => {
                        const groupName = item.getAttribute('data-group');
                        if (groupName) groups.push(groupName);
                    });
                    
                    // Send to server
                    fetch('/config', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                        body: `action=reorder_groups&group_order=${encodeURIComponent(JSON.stringify(groups))}`
                    }).then(response => {
                        if (response.ok) {
                            console.log('分组顺序已更新');
                        }
                    }).catch(err => console.error('更新失败:', err));
                }
            });
            console.log('Sortable initialized on channelAccordion');
        } else {
            console.error('channelAccordion container not found');
        }
        console.log('Sortable and Accordion initialized');
    });

    if (selectDirBtn) {
        selectDirBtn.addEventListener('click', () => {
            if (selectedDirectory) {
                const inputEl = document.getElementById(currentInputId);
                if (inputEl) inputEl.value = selectedDirectory;
                if (dirBrowserModalInstance) dirBrowserModalInstance.hide();
            } else {
                alert('请选择一个目录。');
            }
        });
    }

    // --- Bulk Action Logic ---
    function toggleGroup(checkbox, event) {
        // Temporarily disabled - group checkboxes hidden for testing
        const groupName = checkbox.getAttribute('data-group');
        const items = document.querySelectorAll(`.item-checkbox[data-group="${groupName}"]`);
        items.forEach(item => item.checked = checkbox.checked);
        updateBulkUI();
    }

    function updateBulkUI() {
        const selected = document.querySelectorAll('.item-checkbox:checked');
        const bulkBar = document.getElementById('bulkActionBar');
        const countBadge = document.getElementById('selectedCountBadge');

        if (selected.length > 0) {
            bulkBar.style.display = 'block';
            countBadge.style.display = 'inline-block';
            countBadge.textContent = `已选 ${selected.length}`;
        } else {
            bulkBar.style.display = 'none';
            countBadge.style.display = 'none';
        }

        // Sync group checkboxes
        document.querySelectorAll('.group-checkbox').forEach(groupCb => {
            const groupName = groupCb.getAttribute('data-group');
            const groupItems = document.querySelectorAll(`.item-checkbox[data-group="${groupName}"]`);
            const checkedItems = document.querySelectorAll(`.item-checkbox[data-group="${groupName}"]:checked`);
            groupCb.checked = (groupItems.length > 0 && groupItems.length === checkedItems.length);
            groupCb.indeterminate = (checkedItems.length > 0 && checkedItems.length < groupItems.length);
        });
    }

    function confirmBulkDelete() {
        const selected = document.querySelectorAll('.item-checkbox:checked');
        if (confirm(`确定要彻底删除选中的 ${selected.length} 个监控任务吗？此操作不可撤销。`)) {
            submitBulkAction('delete');
        }
    }

    function submitBulkMove() {
        const selectEl = document.querySelector('select[name="target_group"]');
        let target = selectEl.value;
        if (!target) {
            alert('请选择目标分组。');
            return;
        }
        if (target === 'NEW_GROUP') {
            target = prompt('请输入新分组名称:');
            if (!target || !target.trim()) return;
            target = target.trim();
        }

        // Temporary set target value if it was NEW_GROUP or prompt
        if (selectEl.value === 'NEW_GROUP') {
            const opt = document.createElement('option');
            opt.value = target;
            opt.text = target;
            opt.selected = true;
            selectEl.add(opt);
        }

        submitBulkAction('move');
    }

    function submitBulkAction(subAction) {
        document.getElementById('bulkSubAction').value = subAction;
        const container = document.getElementById('selectedIdsContainer');
        container.innerHTML = '';

        document.querySelectorAll('.item-checkbox:checked').forEach(cb => {
            const hiddenInput = document.createElement('input');
            hiddenInput.type = 'hidden';
            hiddenInput.name = 'selected_ids';
            hiddenInput.value = cb.value;
            container.appendChild(hiddenInput);
        });

        document.getElementById('bulkActionForm').submit();
    }

    function clearSelection() {
        document.querySelectorAll('.item-checkbox, .group-checkbox').forEach(cb => {
            cb.checked = false;
            cb.indeterminate = false;
        });
        updateBulkUI();
    }

    async function fetchTitle(channelId, btnEl, targetInputId = null) {
        if (!channelId) {
            alert('请先输入频道 ID');
            return;
        }

        const icon = btnEl.querySelector('i');
        const originalClass = icon.className;
        icon.className = 'bi bi-arrow-repeat spin'; // Add spin class if you have it or just change icon
        btnEl.disabled = true;

        try {
            const response = await fetch('/api/get_channel_info', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ channel_id: channelId })
            });
            
            // 检查响应类型
            const contentType = response.headers.get("content-type");
            if (!contentType || !contentType.includes("application/json")) {
                const text = await response.text();
                console.error('非 JSON 响应:', text);
                throw new Error('服务器返回了非 JSON 格式的内容 (可能是登录过期或服务器错误)');
            }

            const data = await response.json();

            if (data.success) {
                if (targetInputId) {
                    const input = document.getElementById(targetInputId);
                    if (input) input.value = data.title;
                    alert('获取成功: ' + data.title);
                } else {
                    // It was a list item click, we need to save it to config to make it permanent
                    // But for now, just tell the user they can edit it
                    alert('频道名称是: ' + data.title + '\n点击“编辑”按钮并保存即可更新到列表。');
                }
            } else {
                alert('获取失败: ' + (data.error || '未知错误'));
            }
        } catch (err) {
            alert('请求错误: ' + err.message);
        } finally {
            icon.className = originalClass;
            btnEl.disabled = false;
        }
    }

    // --- Autocomplete Improvement ---
    function showAllGroups(input) {
        input.setAttribute('autocomplete', 'off');
        // Flash a space to trigger the datalist dropdown in some browsers
        if (input.value === '') {
            input.value = ' ';
            setTimeout(() => { if (input.value === ' ') input.value = ''; }, 1);
        }
    }

    // Initialize listeners
    document.addEventListener('DOMContentLoaded', function () {
        // Edit buttons - use event delegation to handle dynamically added content
        document.addEventListener('click', function(e) {
            if (e.target.closest('.edit-btn')) {
                const btn = e.target.closest('.edit-btn');
                try {
                    const data = JSON.parse(btn.getAttribute('data-entry'));
                    console.log('编辑数据:', data);
                    editRestricted(data);
                } catch (error) {
                    console.error('编辑失败:', error);
                    alert('编辑失败，请检查浏览器控制台');
                }
            }
        });

        const hintInputs = [
            'download_directory',
            'keep_video_message',
            'force_forward_all',
            'monitor_video',
            'monitor_photo',
            'monitor_audio',
            'monitor_text'
        ];
        hintInputs.forEach((id) => {
            const el = document.getElementById(id);
            if (!el) return;
            const evt = (el.type === 'text') ? 'input' : 'change';
            el.addEventListener(evt, () => {
                updateForwardOnlyHint();
            });
        });

        updateBulkUI();
        updateForwardOnlyHint();

        const settingsNavLinks = Array.from(document.querySelectorAll('[data-settings-nav]'));
        const settingsJumpLinks = Array.from(document.querySelectorAll('[data-settings-jump]'));
        let settingsJumpTimer = null;
        const isSettingsEditorTarget = (selector) => selector === '#section-editor';
        const isSettingsModalTarget = (selector) => ['#section-services', '#section-bot'].includes(selector);

        const jumpToSettingsSection = (targetSelector) => {
            if (isSettingsEditorTarget(targetSelector)) {
                openRestrictedEditorModal(true);
                return;
            }
            if (isSettingsModalTarget(targetSelector)) {
                openSettingsSectionModal(targetSelector);
                return;
            }
            const target = document.querySelector(targetSelector);
            if (!target) return;

            if (settingsJumpTimer) {
                clearTimeout(settingsJumpTimer);
                settingsJumpTimer = null;
            }

            document.querySelectorAll('.settings-section.is-jumping').forEach((section) => {
                section.classList.remove('is-jumping');
            });

            target.scrollIntoView({ behavior: 'smooth', block: 'start' });
            target.classList.add('is-jumping');
            settingsJumpTimer = window.setTimeout(() => {
                target.classList.remove('is-jumping');
            }, 1400);
        };

        settingsJumpLinks.forEach((link) => {
            link.addEventListener('click', (event) => {
                event.preventDefault();
                jumpToSettingsSection(link.getAttribute('href'));
            });
        });

        const serviceItemHashes = ['#startupScanCollapse', '#hdhiveSettingsCollapse', '#selfServiceSettingsCollapse'];
        if (window.location.hash && isSettingsEditorTarget(window.location.hash)) {
            window.setTimeout(() => jumpToSettingsSection(window.location.hash), 80);
        } else if (window.location.hash && isSettingsModalTarget(window.location.hash)) {
            window.setTimeout(() => jumpToSettingsSection(window.location.hash), 80);
        } else if (serviceItemHashes.includes(window.location.hash)) {
            window.setTimeout(() => openServiceSettingsItem(window.location.hash), 80);
        }

        if (settingsNavLinks.length > 0) {
            const sections = settingsNavLinks
                .filter(link => !isSettingsEditorTarget(link.getAttribute('href')))
                .map(link => document.querySelector(link.getAttribute('href')))
                .filter(Boolean);

            const updateSettingsNav = () => {
                if (sections.length === 0) return;
                const offset = window.innerWidth < 992 ? 140 : 96;
                let activeId = sections[0].id;
                sections.forEach((section) => {
                    const rect = section.getBoundingClientRect();
                    if (rect.top - offset <= 0) {
                        activeId = section.id;
                    }
                });
                settingsNavLinks.forEach((link) => {
                    link.classList.toggle('active', link.getAttribute('href') === `#${activeId}`);
                });
            };

            settingsNavLinks.forEach((link) => {
                link.addEventListener('click', (event) => {
                    if (isSettingsEditorTarget(link.getAttribute('href'))) {
                        event.preventDefault();
                        openRestrictedEditorModal(true);
                        return;
                    }
                    settingsNavLinks.forEach(item => item.classList.remove('active'));
                    link.classList.add('active');
                });
            });

            updateSettingsNav();
            window.addEventListener('scroll', updateSettingsNav, { passive: true });
            window.addEventListener('resize', updateSettingsNav);
        }

        console.log('页面初始化完成');

        const hdhiveTestBtn = document.getElementById('hdhiveTestBtn');
        const hdhiveTestResult = document.getElementById('hdhiveTestResult');
        const hdhiveSymediaRelayCreateTokenBtn = document.getElementById('hdhiveSymediaRelayCreateTokenBtn');
        const hdhiveSymediaRelayTokenCopyBtn = document.getElementById('hdhiveSymediaRelayTokenCopyBtn');
        const hdhiveSymediaRelayTokenOutput = document.getElementById('hdhiveSymediaRelayTokenOutput');
        const hdhiveSymediaRelayTokenResult = document.getElementById('hdhiveSymediaRelayTokenResult');
        const hdhiveSymediaRelayTokenLabel = document.getElementById('hdhive_symedia_bridge_relay_token_label');
        const hdhiveSymediaRelayTokenScope = document.getElementById('hdhive_symedia_bridge_relay_token_scope');

        const setHdhiveTestButtons = (disabled) => {
            if (hdhiveTestBtn) hdhiveTestBtn.disabled = disabled;
        };

        const setHdhiveSymediaRelayTokenButton = (disabled) => {
            if (hdhiveSymediaRelayCreateTokenBtn) hdhiveSymediaRelayCreateTokenBtn.disabled = disabled;
        };

        const runHdhiveTest = async () => {
            if (!hdhiveTestResult) return;
            setHdhiveTestButtons(true);
            hdhiveTestResult.textContent = '正在测试...';
            hdhiveTestResult.className = 'form-text text-muted';
            try {
                const response = await fetch((CFG_BOOT.hdhiveTestConnectionUrl || '/api/hdhive/test_connection'), {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ mode: 'auto' })
                });
                const data = await response.json();
                if (data.success) {
                    hdhiveTestResult.textContent = data.message || 'API / 桥接可用';
                    hdhiveTestResult.className = 'form-text text-success';
                } else {
                    hdhiveTestResult.textContent = data.message || 'API / 桥接不可用';
                    hdhiveTestResult.className = 'form-text text-danger';
                }
                if (data.details && Array.isArray(data.details) && data.details.length > 0) {
                    hdhiveTestResult.textContent += ' | ' + data.details.slice(0, 3).join(' ; ');
                }
            } catch (err) {
                hdhiveTestResult.textContent = '测试失败: ' + err.message;
                hdhiveTestResult.className = 'form-text text-danger';
            } finally {
                setHdhiveTestButtons(false);
            }
        };

        if (hdhiveTestBtn && hdhiveTestResult) {
            hdhiveTestBtn.addEventListener('click', async function () {
                await runHdhiveTest();
            });
        }

        if (hdhiveSymediaRelayCreateTokenBtn && hdhiveSymediaRelayTokenOutput && hdhiveSymediaRelayTokenResult) {
            hdhiveSymediaRelayCreateTokenBtn.addEventListener('click', async function () {
                setHdhiveSymediaRelayTokenButton(true);
                hdhiveSymediaRelayTokenResult.textContent = '正在生成 Token...';
                hdhiveSymediaRelayTokenResult.className = 'form-text text-muted';
                hdhiveSymediaRelayTokenOutput.value = '';
                try {
                    const response = await fetch((CFG_BOOT.hdhiveRelayCreateTokenUrl || '/api/hdhive/symedia-relay/tokens'), {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            label: hdhiveSymediaRelayTokenLabel ? hdhiveSymediaRelayTokenLabel.value : '',
                            scope: hdhiveSymediaRelayTokenScope ? hdhiveSymediaRelayTokenScope.value : 'query resolve'
                        })
                    });
                    const data = await response.json();
                    if (data && data.success && data.token) {
                        hdhiveSymediaRelayTokenOutput.value = data.token;
                        const base = data.relay_base_url ? `网关地址: ${data.relay_base_url}` : '';
                        hdhiveSymediaRelayTokenResult.textContent = base || (data.message || 'Token 已生成');
                        hdhiveSymediaRelayTokenResult.className = 'form-text text-success';
                    } else {
                        hdhiveSymediaRelayTokenResult.textContent = (data && data.message) ? data.message : '生成 Token 失败';
                        hdhiveSymediaRelayTokenResult.className = 'form-text text-danger';
                    }
                } catch (err) {
                    hdhiveSymediaRelayTokenResult.textContent = '生成 Token 失败: ' + err.message;
                    hdhiveSymediaRelayTokenResult.className = 'form-text text-danger';
                } finally {
                    setHdhiveSymediaRelayTokenButton(false);
                }
            });
        }

        if (hdhiveSymediaRelayTokenCopyBtn && hdhiveSymediaRelayTokenOutput && hdhiveSymediaRelayTokenResult) {
            hdhiveSymediaRelayTokenCopyBtn.addEventListener('click', async function () {
                const token = hdhiveSymediaRelayTokenOutput.value || '';
                if (!token) {
                    hdhiveSymediaRelayTokenResult.textContent = '当前没有可复制的 Token';
                    hdhiveSymediaRelayTokenResult.className = 'form-text text-warning';
                    return;
                }
                try {
                    await navigator.clipboard.writeText(token);
                    hdhiveSymediaRelayTokenResult.textContent = 'Token 已复制';
                    hdhiveSymediaRelayTokenResult.className = 'form-text text-success';
                } catch (err) {
                    hdhiveSymediaRelayTokenOutput.focus();
                    hdhiveSymediaRelayTokenOutput.select();
                    hdhiveSymediaRelayTokenResult.textContent = '复制失败，请手动选择 Token';
                    hdhiveSymediaRelayTokenResult.className = 'form-text text-warning';
                }
            });
        }
    });


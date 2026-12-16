(function () {
    const THEME_KEY = 'tfm-color-theme';
    const SKIN_KEY = 'tfm-ui-skin';
    const SKINS = ['minimal', 'cinema', 'bento'];
    const SKIN_META = {
        minimal: {
            label: '极简风',
            lightColor: '#4f46e5',
            darkColor: '#090a0f',
        },
        cinema: {
            label: '影院毛玻璃',
            lightColor: '#0284c7',
            darkColor: '#070b14',
        },
        bento: {
            label: '精致紫 Bento',
            lightColor: '#7c3aed',
            darkColor: '#100d1a',
        },
    };
    const root = document.documentElement;
    let transitionTimer = null;
    let toastTimer = null;

    function readTheme() {
        try {
            return localStorage.getItem(THEME_KEY) === 'dark' ? 'dark' : 'light';
        } catch (error) {
            return 'light';
        }
    }

    function readSkin() {
        try {
            const saved = localStorage.getItem(SKIN_KEY);
            return SKINS.includes(saved) ? saved : 'minimal';
        } catch (error) {
            return 'minimal';
        }
    }

    function syncMetaThemeColor(theme, skin) {
        const meta = document.querySelector('meta[name="theme-color"]');
        if (!meta) return;
        const info = SKIN_META[skin] || SKIN_META.minimal;
        meta.setAttribute('content', theme === 'dark' ? info.darkColor : info.lightColor);
    }

    function updateThemeControls(theme) {
        const isDark = theme === 'dark';
        document.querySelectorAll('[data-theme-toggle]').forEach((button) => {
            const label = isDark ? '切换到浅色主题' : '切换到深色主题';
            button.setAttribute('aria-label', label);
            button.setAttribute('title', label);
            button.setAttribute('aria-pressed', String(isDark));

            const icon = button.querySelector('[data-theme-icon]');
            if (icon) {
                icon.className = `bi ${isDark ? 'bi-sun' : 'bi-moon-stars'}`;
                icon.setAttribute('data-theme-icon', '');
            }
        });
    }

    function updateSkinControls(skin) {
        const info = SKIN_META[skin] || SKIN_META.minimal;
        document.querySelectorAll('[data-skin-option]').forEach((button) => {
            const active = button.getAttribute('data-skin-option') === skin;
            button.classList.toggle('is-active', active);
            button.setAttribute('aria-pressed', String(active));
        });
        document.querySelectorAll('[data-skin-cycle]').forEach((button) => {
            const label = `切换皮肤（当前：${info.label}）`;
            button.setAttribute('aria-label', label);
            button.setAttribute('title', label);
        });
    }

    function showSkinToast(skin) {
        if (!document.body) return;
        const info = SKIN_META[skin] || SKIN_META.minimal;
        let toast = document.getElementById('tfmSkinToast');
        if (!toast) {
            toast = document.createElement('div');
            toast.id = 'tfmSkinToast';
            toast.className = 'skin-toast';
            toast.setAttribute('role', 'status');
            toast.setAttribute('aria-live', 'polite');
            document.body.appendChild(toast);
        }
        toast.textContent = `皮肤已切换：${info.label}`;
        toast.classList.add('is-visible');
        if (toastTimer) clearTimeout(toastTimer);
        toastTimer = setTimeout(() => {
            toast.classList.remove('is-visible');
        }, 1600);
    }

    function enableSmoothTransition() {
        root.classList.add('skin-transitioning');
        if (transitionTimer) clearTimeout(transitionTimer);
        transitionTimer = setTimeout(() => {
            root.classList.remove('skin-transitioning');
        }, 260);
    }

    function applyTheme(theme, persist) {
        const normalized = theme === 'dark' ? 'dark' : 'light';
        root.setAttribute('data-theme', normalized);
        root.style.colorScheme = normalized;
        syncMetaThemeColor(normalized, root.getAttribute('data-skin') || 'minimal');

        if (persist) {
            try {
                localStorage.setItem(THEME_KEY, normalized);
            } catch (error) {}
        }

        updateThemeControls(normalized);
        window.dispatchEvent(new CustomEvent('tfm:theme-change', { detail: { theme: normalized } }));
    }

    function applySkin(skin, persist, announce) {
        const normalized = SKINS.includes(skin) ? skin : 'minimal';
        if (persist) {
            enableSmoothTransition();
        }
        root.setAttribute('data-skin', normalized);
        syncMetaThemeColor(root.getAttribute('data-theme') || 'light', normalized);

        if (persist) {
            try {
                localStorage.setItem(SKIN_KEY, normalized);
            } catch (error) {}
        }

        updateSkinControls(normalized);
        if (announce) {
            showSkinToast(normalized);
        }
        window.dispatchEvent(new CustomEvent('tfm:skin-change', { detail: { skin: normalized } }));
    }

    function cycleSkin() {
        const current = root.getAttribute('data-skin') || 'minimal';
        const idx = SKINS.indexOf(current);
        const next = SKINS[(idx + 1) % SKINS.length];
        applySkin(next, true, true);
    }

    // Apply synchronously before first paint to avoid flash
    const initialSkin = readSkin();
    const initialTheme = readTheme();
    root.setAttribute('data-skin', initialSkin);
    applyTheme(initialTheme, false);
    applySkin(initialSkin, false, false);

    window.TFMTheme = {
        skins: SKINS.slice(),
        getTheme: () => root.getAttribute('data-theme') || 'light',
        setTheme: (theme) => applyTheme(theme, true),
        getSkin: () => root.getAttribute('data-skin') || 'minimal',
        setSkin: (skin) => applySkin(skin, true, true),
        cycleSkin,
    };

    document.addEventListener('DOMContentLoaded', () => {
        updateThemeControls(root.getAttribute('data-theme') || 'light');
        updateSkinControls(root.getAttribute('data-skin') || 'minimal');

        document.querySelectorAll('[data-theme-toggle]').forEach((button) => {
            button.addEventListener('click', () => {
                enableSmoothTransition();
                const nextTheme = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
                applyTheme(nextTheme, true);
            });
        });

        document.querySelectorAll('[data-skin-option]').forEach((button) => {
            button.addEventListener('click', () => {
                const targetSkin = button.getAttribute('data-skin-option');
                if (targetSkin && targetSkin !== root.getAttribute('data-skin')) {
                    applySkin(targetSkin, true, true);
                }
            });
        });

        document.querySelectorAll('[data-skin-cycle]').forEach((button) => {
            button.addEventListener('click', () => {
                cycleSkin();
            });
        });
    });
})();

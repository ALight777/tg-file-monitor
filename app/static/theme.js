(function () {
    const storageKey = 'tfm-color-theme';
    const root = document.documentElement;

    function readTheme() {
        try {
            return localStorage.getItem(storageKey) === 'dark' ? 'dark' : 'light';
        } catch (error) {
            return 'light';
        }
    }

    function updateControls(theme) {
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

    function applyTheme(theme, persist) {
        const normalized = theme === 'dark' ? 'dark' : 'light';
        root.setAttribute('data-theme', normalized);
        root.style.colorScheme = normalized;

        const themeColor = document.querySelector('meta[name="theme-color"]');
        if (themeColor) {
            themeColor.setAttribute('content', normalized === 'dark' ? '#0E1116' : '#9155FD');
        }

        if (persist) {
            try {
                localStorage.setItem(storageKey, normalized);
            } catch (error) {}
        }

        updateControls(normalized);
    }

    applyTheme(readTheme(), false);

    document.addEventListener('DOMContentLoaded', () => {
        updateControls(root.getAttribute('data-theme') || 'light');
        document.querySelectorAll('[data-theme-toggle]').forEach((button) => {
            button.addEventListener('click', () => {
                const nextTheme = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
                applyTheme(nextTheme, true);
            });
        });
    });
})();

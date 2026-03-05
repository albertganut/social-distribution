/**
 * Layout Switcher for Posts
 * Handles switching between list, grid, and masonry layouts with smooth transitions
 */

(function() {
    'use strict';

    // Get saved layout preference or default to 'list'
    function getSavedLayout() {
        try {
            return localStorage.getItem('postLayout') || 'list';
        } catch (e) {
            return 'list';
        }
    }

    // Save layout preference
    function saveLayout(layout) {
        try {
            localStorage.setItem('postLayout', layout);
        } catch (e) {
            // Ignore if localStorage is not available
        }
    }

    // Initialize layout switcher
    function initLayoutSwitcher() {
        const container = document.getElementById('entries-container');
        if (!container) return;

        const layoutBtns = document.querySelectorAll('.layout-btn');
        if (layoutBtns.length === 0) return;

        // Get saved layout
        const savedLayout = getSavedLayout();
        
        // Set initial layout
        setLayout(savedLayout, false);

        // Add click handlers to layout buttons
        layoutBtns.forEach(btn => {
            btn.addEventListener('click', function() {
                const layout = this.getAttribute('data-layout');
                setLayout(layout, true);
            });
        });
    }

    // Set the layout with smooth transition
    function setLayout(layout, animate = true) {
        const container = document.getElementById('entries-container');
        if (!container) return;

        const entries = container.querySelectorAll('.entry');
        const layoutBtns = document.querySelectorAll('.layout-btn');

        // Update active button
        layoutBtns.forEach(btn => {
            if (btn.getAttribute('data-layout') === layout) {
                btn.classList.add('active');
            } else {
                btn.classList.remove('active');
            }
        });

        if (animate) {
            // Add transitioning class for smooth animation
            entries.forEach(entry => {
                entry.classList.add('layout-transitioning');
            });

            // Small delay to ensure class is applied
            setTimeout(() => {
                container.setAttribute('data-layout', layout);
                
                // Remove transitioning class after animation
                setTimeout(() => {
                    entries.forEach(entry => {
                        entry.classList.remove('layout-transitioning');
                    });
                }, 400);
            }, 10);
        } else {
            // Set layout immediately without animation
            container.setAttribute('data-layout', layout);
        }

        // Save preference
        saveLayout(layout);
    }

    // Initialize when DOM is ready
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initLayoutSwitcher);
    } else {
        initLayoutSwitcher();
    }

    // Handle window resize for masonry layout
    let resizeTimer;
    window.addEventListener('resize', function() {
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(function() {
            const container = document.getElementById('entries-container');
            if (container && container.getAttribute('data-layout') === 'masonry') {
                // Force reflow for masonry
                container.style.display = 'none';
                container.offsetHeight; // Trigger reflow
                container.style.display = '';
            }
        }, 250);
    });
})();

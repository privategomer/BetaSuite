import { defineConfig, mergeConfig } from 'vitest/config';
import vite from '../../vite.config.ts';

export default mergeConfig( vite, defineConfig( {
  test: {
    include: [ 'tests/components/**/*.test.{ts,tsx}' ],
    environment: 'jsdom',
    css: true,
  },
} ) );

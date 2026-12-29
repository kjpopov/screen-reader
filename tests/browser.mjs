import {execFileSync} from 'node:child_process';
import test from 'node:test';

test('offline reader streams, resumes, downloads and replays PCM', () => {
  execFileSync(process.env.PYTHON || 'python3', ['-I', 'tests/browser.py'], {
    stdio: 'inherit', timeout: 60000,
  });
});

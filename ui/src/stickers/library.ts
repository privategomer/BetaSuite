import { engineRequest } from '../engine/client';

export interface Sticker {
  readonly hash: string;
  readonly name: string;
  readonly path: string;
  readonly labels: readonly string[];
  readonly eligible?: boolean;
}

interface Library {
  readonly stickers: readonly Sticker[];
  readonly labels: readonly string[];
}

export async function listStickers(): Promise<Library> {
  return await engineRequest( 'stickers.list' ) as Library;
}

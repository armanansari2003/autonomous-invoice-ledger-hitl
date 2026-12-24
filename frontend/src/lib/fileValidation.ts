export interface QueuedFileEntry {
  id: string;
  file: File;
  isValid: boolean;
  errorReason: string | null;
}

export const MAX_BATCH_FILES = 50;
export const MAX_FILE_BYTES = 15 * 1024 * 1024; // 15 MB Stage 1 limit

const ALLOWED_MIME_TYPES = new Set([
  "application/pdf",
  "image/png",
  "image/jpeg",
  "image/jpg",
  "image/webp",
]);

export async function hasValidDocumentMagicBytes(file: File): Promise<boolean> {
  try {
    const headerBuffer = await file.slice(0, 16).arrayBuffer();
    const bytes = new Uint8Array(headerBuffer);
    if (bytes.length < 4) return false;

    const isPdf =
      bytes[0] === 0x25 &&
      bytes[1] === 0x50 &&
      bytes[2] === 0x44 &&
      bytes[3] === 0x46;

    const isPng =
      bytes.length >= 8 &&
      bytes[0] === 0x89 &&
      bytes[1] === 0x50 &&
      bytes[2] === 0x4e &&
      bytes[3] === 0x47 &&
      bytes[4] === 0x0d &&
      bytes[5] === 0x0a &&
      bytes[6] === 0x1a &&
      bytes[7] === 0x0a;

    const isJpeg = bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff;

    const isWebp =
      bytes.length >= 12 &&
      bytes[0] === 0x52 &&
      bytes[1] === 0x49 &&
      bytes[2] === 0x46 &&
      bytes[3] === 0x46 &&
      bytes[8] === 0x57 &&
      bytes[9] === 0x45 &&
      bytes[10] === 0x42 &&
      bytes[11] === 0x50;

    return isPdf || isPng || isJpeg || isWebp;
  } catch {
    return false;
  }
}

export async function inspectSingleFile(file: File): Promise<QueuedFileEntry> {
  const id = `${file.name}-${file.size}-${file.lastModified}-${Math.random()
    .toString(36)
    .slice(2, 7)}`;

  if (file.size <= 0) {
    return { id, file, isValid: false, errorReason: "Empty file (0 KB)" };
  }

  const lowerMime = (file.type || "").toLowerCase();
  if (lowerMime.startsWith("video/") || lowerMime.startsWith("audio/")) {
    return {
      id,
      file,
      isValid: false,
      errorReason: "Audio/Video media blocked",
    };
  }

  const extValid = /\.(pdf|png|jpe?g|webp)$/i.test(file.name);
  if ((!lowerMime || !ALLOWED_MIME_TYPES.has(lowerMime)) && !extValid) {
    return {
      id,
      file,
      isValid: false,
      errorReason: "Unsupported format (PDF/Image only)",
    };
  }

  if (file.size > MAX_FILE_BYTES) {
    return {
      id,
      file,
      isValid: false,
      errorReason: "Exceeds 15 MB limit",
    };
  }

  const validSig = await hasValidDocumentMagicBytes(file);
  if (!validSig) {
    return {
      id,
      file,
      isValid: false,
      errorReason: "Invalid PDF/Image binary signature",
    };
  }

  return { id, file, isValid: true, errorReason: null };
}

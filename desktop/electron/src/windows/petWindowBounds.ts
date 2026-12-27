export type PetWindowBounds = {
  x: number;
  y: number;
  width: number;
  height: number;
};

export type DisplayWorkArea = {
  x: number;
  y: number;
  width: number;
  height: number;
};

export const PET_WINDOW_WIDTH = 300;
export const PET_WINDOW_HEIGHT = 330;
export const PET_WINDOW_MARGIN = 18;

function petWindowSize(workArea: DisplayWorkArea): Pick<PetWindowBounds, "width" | "height"> {
  return {
    width: Math.min(PET_WINDOW_WIDTH, Math.max(0, workArea.width)),
    height: Math.min(PET_WINDOW_HEIGHT, Math.max(0, workArea.height)),
  };
}

export function defaultPetWindowBounds(workArea: DisplayWorkArea): PetWindowBounds {
  const { width, height } = petWindowSize(workArea);
  return {
    x: workArea.x + Math.max(0, workArea.width - width - PET_WINDOW_MARGIN),
    y: workArea.y + Math.max(0, workArea.height - height - PET_WINDOW_MARGIN),
    width,
    height,
  };
}

export function clampPetWindowBounds(
  candidate: Pick<PetWindowBounds, "x" | "y">,
  workArea: DisplayWorkArea,
): PetWindowBounds {
  const { width, height } = petWindowSize(workArea);
  const maxX = workArea.x + Math.max(0, workArea.width - width);
  const maxY = workArea.y + Math.max(0, workArea.height - height);
  return {
    x: Math.min(maxX, Math.max(workArea.x, Math.round(candidate.x))),
    y: Math.min(maxY, Math.max(workArea.y, Math.round(candidate.y))),
    width,
    height,
  };
}

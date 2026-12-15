import { ActionIcon } from '@mantine/core';
import { useElementSize } from '@mantine/hooks';
import { IconMaximize } from '@tabler/icons-react';
import { t as tx } from '../../i18n';
import { shotSpot, shotUrl, type Role } from './guide';
import classes from './Guide.module.css';

// The screenshot viewports (guide-shots/capture.ts), and the width below which a picture is too
// small to read. A smaller space shows the part around the ringed control instead of the whole.
const SIZE = {
  players: { width: 390, height: 780, readable: 330 },
  organizers: { width: 1100, height: 760, readable: 760 },
};

const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));

/** A screenshot that uses the space it gets. The ringed control is a button that goes on. */
export function GuidePicture({
  role,
  shot,
  alt,
  onNext,
  onEnlarge,
}: {
  role: Role;
  shot: string;
  alt: string;
  onNext: () => void;
  onEnlarge: () => void;
}) {
  const { ref, width: roomX, height: roomY } = useElementSize<HTMLDivElement>();
  const spot = shotSpot(shot);
  const size = SIZE[role];
  const ratio = size.width / size.height;
  const whole = Math.min(roomX, roomY * ratio, size.width);
  let width = whole;
  if (spot && whole < size.readable) {
    // Never so large that the ring itself does not fit.
    const ringFits = Math.min((roomX * 92) / spot[2], (roomY * 92 * ratio) / spot[3]);
    width = Math.max(whole, Math.min(size.readable, ringFits));
  }
  const height = width / ratio;
  const box = { width: Math.min(roomX, width), height: Math.min(roomY, height) };
  const [x, y, w, h] = spot ?? [0, 0, 100, 100];
  const left = clamp(box.width / 2 - ((x + w / 2) / 100) * width, box.width - width, 0);
  const top = clamp(box.height / 2 - ((y + h / 2) / 100) * height, box.height - height, 0);
  // The enlarge button takes the corner that is away from the ring.
  const ringLow = top + ((y + h / 2) / 100) * height > box.height / 2;
  return (
    <div ref={ref} className={classes.room}>
      {width > 0 && (
        <div className={classes.picture} style={box}>
          <div className={classes.sheet} style={{ width, height, left, top }}>
            <img src={shotUrl(shot)} alt={alt} draggable={false} />
            {spot && (
              <button
                type="button"
                className={classes.spot}
                aria-label={tx('Tap the highlighted control to continue')}
                onClick={onNext}
                style={{ left: `${x}%`, top: `${y}%`, width: `${w}%`, height: `${h}%` }}
              />
            )}
          </div>
          <ActionIcon
            className={classes.enlarge}
            data-top={(spot && ringLow) || undefined}
            variant="default"
            size="lg"
            aria-label={`${alt}: ${tx('Enlarge')}`}
            onClick={onEnlarge}
          >
            <IconMaximize size={18} aria-hidden />
          </ActionIcon>
        </div>
      )}
    </div>
  );
}

import { useState } from 'react';
import { useControl } from '@/lib/controlHub';
import { Button } from '@heroui/react';
import { IconArrowLeft, IconArrowRight } from '@tabler/icons-react';

type ActuatorMode = 'closed-loop' | 'open-loop' | 'scan';

interface ActuatorState {
    channels: Array<{
        type: 'linear' | 'rotation';
        targetPosition: number; // mV (scan) | µm (closed-loop)
        actualPosition: number; // mV (scan) | µm (closed-loop)
        mode: ActuatorMode;
        supportedModes: ActuatorMode[];
        velocity?: number;
    }>;
}

const CHANNEL = 1;

const mvFormatter = new Intl.NumberFormat(undefined, {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
});

export function SmaractJog({ label }: { label?: React.ReactNode }) {
    const { isConnected, state, action } = useControl<ActuatorState>('smaract');
    const [stepMv, setStepMv] = useState(300);

    if (!isConnected || !state?.channels?.[CHANNEL]) return '–';

    const channel = state.channels[CHANNEL];

    if (channel.mode !== 'scan') {
        return (
            <div className="text-xs text-warning px-2 py-1 rounded-lg border border-warning-200">
                Channel {CHANNEL}: not in scan mode
            </div>
        );
    }

    const jog = (dir: 1 | -1) => {
        // targetPosition und stepMv sind beide in mV → direkt addieren
        const newPos = channel.targetPosition + dir * stepMv;
        action('move_to', CHANNEL, newPos, 'scan');
    };

    const delta = channel.targetPosition - channel.actualPosition;

    return (
        <div
            tabIndex={0}
            onKeyDown={(e) => {
                if (e.repeat) return;
                if (e.key === 'ArrowLeft')  { e.preventDefault(); jog(-1); }
                if (e.key === 'ArrowRight') { e.preventDefault(); jog(1);  }
            }}
            className="flex flex-col items-center gap-1 px-2 py-1 rounded-lg border border-default-200 hover:border-default-400 focus:border-primary focus:outline-none transition-colors w-fit"
            title="Focus + ← → to jog"
        >
            <div className="flex items-center gap-0.5">
                <Button
                    isIconOnly size="sm" variant="flat" className="w-7 h-8 min-w-0"
                    onPress={() => jog(-1)}
                >
                    <IconArrowLeft size="0.85em" />
                </Button>

                {/* stopPropagation verhindert, dass Pfeiltasten im Input den Jog auslösen */}
                <div
                    className="flex items-center border border-default-300 rounded-md px-1.5 h-8 w-24 bg-default-100"
                    onKeyDown={(e) => e.stopPropagation()}
                >
                    <input
                        type="number"
                        step="10"
                        min="1"
                        value={stepMv}
                        onChange={(e) => {
                            const v = parseInt(e.target.value);
                            if (!isNaN(v) && v >= 1) setStepMv(v);
                        }}
                        className="w-full bg-transparent text-xs text-center outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                    />
                    <span className="text-xs text-default-400">mV</span>
                </div>

                <Button
                    isIconOnly size="sm" variant="flat" className="w-7 h-8 min-w-0"
                    onPress={() => jog(1)}
                >
                    <IconArrowRight size="0.85em" />
                </Button>
            </div>

            {/* Position */}
            <div className="flex items-center gap-1">
                {label && <span className="text-xs text-default-400">{label}</span>}
               
            </div>
        </div>
    );
}

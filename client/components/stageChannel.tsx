import { useState } from 'react';
import { useControl } from '@/lib/controlHub';
import { Button, Popover, PopoverContent, PopoverTrigger } from '@heroui/react';
import {
    IconMinus,
    IconPlug,
    IconPlugConnected,
    IconPlugConnectedX,
    IconPlus,
    IconSettings,
} from '@tabler/icons-react';
import { FormattedNumericInput } from './formattedNumberInput';

export interface StageState {
    connected?: boolean;
    channels: {
        type: 'linear' | 'rotation' | 'slider';
        actualPosition: number;
        targetPosition: number;
    }[];
}

export function StageChannel({
    channel: channelIndex,
    offsetVariableName,
    label,
}: {
    channel: number;
    offsetVariableName?: string;
    label?: React.ReactNode;
}) {
    const { isConnected, state, action } = useControl<StageState>('elliptec');
    const { state: constantsState, action: constantsAction } =
        useControl<Record<string, number>>('constants');

    const [jogStep, setJogStep] = useState(1);
    const [editing, setEditing] = useState(false);
    const [editValue, setEditValue] = useState('');
    const [busyAction, setBusyAction] = useState<string | null>(null);

    if (
        !isConnected ||
        !state ||
        (offsetVariableName && !constantsState) ||
        !state.channels[channelIndex]
    )
        return '–';

    const offset = offsetVariableName ? constantsState![offsetVariableName] : 0;
    const channel = state.channels[channelIndex];
    const isDeviceConnected = state.connected !== false;
    const unit = channel.type === 'linear' ? ' mm' : '°';

    const displayValue = channel.targetPosition - offset;
    const delta = channel.targetPosition - channel.actualPosition;

    const jog = (dir: 1 | -1) =>
        action('set_position', channelIndex, channel.targetPosition + dir * jogStep);

    const stopProp = (e: React.MouseEvent) => e.stopPropagation();

    // connect / disconnect / reconnect act on the whole Elliptec controller (all channels), not only this channel
    const runDeviceAction = (name: 'connect' | 'disconnect' | 'reconnect') => {
        setBusyAction(name);
        Promise.resolve(action(name))
            .catch((e) => console.error(`Elliptec ${name} failed`, e))
            .finally(() => setBusyAction(null));
    };
    const toggleAction = isDeviceConnected ? 'disconnect' : 'connect';

    const openEditing = () => {
        setEditValue(parseFloat(displayValue.toFixed(1)).toString());
        setEditing(true);
    };

    const commitEdit = () => {
        const v = parseFloat(parseFloat(editValue).toFixed(1));
        if (!isNaN(v)) action('set_position', channelIndex, v + offset);
        setEditing(false);
    };

    if (editing) {
        return (
            <div
                className="flex items-center gap-1 px-2 py-1 rounded-lg border border-primary cursor-pointer"
                onClick={() => setEditing(false)}
            >
                <span className="text-xs text-default-400 select-none">{label}</span>
                <div
                    className="flex items-center border border-default-300 rounded-md px-1.5 h-8 bg-default-100"
                    onClick={stopProp}
                >
                    <input
                        type="number"
                        step="0.1"
                        autoFocus
                        value={editValue}
                        onChange={(e) => setEditValue(e.target.value)}
                        onBlur={commitEdit}
                        onKeyDown={(e) => {
                            if (e.key === 'Enter') commitEdit();
                            if (e.key === 'Escape') setEditing(false);
                        }}
                        className="w-16 bg-transparent text-xs text-center outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                    />
                    <span className="text-xs text-default-400">{unit}</span>
                </div>
            </div>
        );
    }

    return (
        <div
            className={`flex items-center gap-2 px-2 py-1 rounded-lg border ${isDeviceConnected ? 'border-default-200 hover:border-default-400' : 'border-warning'} transition-colors select-none`}
            onClick={openEditing}
            title={isDeviceConnected ? 'Click to enter value directly' : 'Elliptec disconnected'}
        >
            {/* Jog-Controls rechts */}
            <div className="flex flex-col items-center gap-0.5 ml-auto" onClick={stopProp}>
                {/* Obere Zeile: − step + settings */}
                <div className="flex items-center gap-0.5">
                    <Button isIconOnly size="sm" variant="flat" className="w-7 h-8 min-w-0" onPress={() => jog(-1)}>
                        <IconMinus size="0.85em" />
                    </Button>

                    <div className="flex items-center border border-default-300 rounded-md px-1.5 h-8 w-16 bg-default-100">
                        <input
                            type="number"
                            step="0.1"
                            min="0.1"
                            value={parseFloat(jogStep.toFixed(1))}
                            onChange={(e) => {
                                const v = parseFloat(parseFloat(e.target.value).toFixed(1));
                                if (!isNaN(v) && v > 0) setJogStep(v);
                            }}
                            className="w-full bg-transparent text-xs text-center outline-none [appearance:textfield] [&::-webkit-outer-spin-button]:appearance-none [&::-webkit-inner-spin-button]:appearance-none"
                        />
                        <span className="text-xs text-default-400">{unit}</span>
                    </div>

                    <Button isIconOnly size="sm" variant="flat" className="w-7 h-8 min-w-0" onPress={() => jog(1)}>
                        <IconPlus size="0.85em" />
                    </Button>

                    <Popover>
                        <PopoverTrigger>
                            <Button isIconOnly size="sm" variant="light" className="w-7 h-8 min-w-0">
                                <IconSettings size="0.85em" />
                            </Button>
                        </PopoverTrigger>
                        <PopoverContent aria-label="Stage settings" className="grid gap-2 py-2">
                            {offsetVariableName && (
                                <FormattedNumericInput
                                    label="Offset"
                                    value={offset}
                                    onChange={(value) =>
                                        constantsAction('set', offsetVariableName, value)
                                    }
                                    endContent={unit}
                                />
                            )}
                            <Button
                                variant="flat"
                                startContent={busyAction !== 'reconnect' && <IconPlugConnected size="1.2em" />}
                                isLoading={busyAction === 'reconnect'}
                                isDisabled={busyAction !== null}
                                onPress={() => runDeviceAction('reconnect')}
                            >
                                Reconnect Elliptec
                            </Button>
                            <Button
                                variant="flat"
                                color={isDeviceConnected ? 'default' : 'warning'}
                                startContent={
                                    busyAction !== toggleAction &&
                                    (isDeviceConnected ? (
                                        <IconPlugConnectedX size="1.2em" />
                                    ) : (
                                        <IconPlug size="1.2em" />
                                    ))
                                }
                                isLoading={busyAction === toggleAction}
                                isDisabled={busyAction !== null}
                                onPress={() => runDeviceAction(toggleAction)}
                            >
                                {isDeviceConnected ? 'Disconnect Elliptec' : 'Connect Elliptec'}
                            </Button>
                        </PopoverContent>
                    </Popover>
                </div>

                {/* Untere Zeile: Label + Wert + Delta */}
                <div
                    className="flex items-center gap-1 cursor-pointer"
                    onClick={openEditing}
                >
                    <span className="text-xs text-default-500 min-w-fit">{label}</span>
                    <span className="text-xs text-default-500">
                        {displayValue.toFixed(1)}{unit}
                    </span>
                    {Math.abs(delta) >= 0.1 && (
                        <span className="text-xs text-danger">
                            Δ{delta.toFixed(1)}{unit}
                        </span>
                    )}
                </div>
            </div>
        </div>
    );
}

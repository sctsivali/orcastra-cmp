/** Start, stop and restart controls for the instance behind a terminal window. */

"use client";

import * as React from "react";
import { useState, useCallback } from "react";
import {
  Play,
  Square,
  RotateCcw,
  Loader2,
  AlertTriangle,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { cn } from "@/lib/utils";
import { POWER_ACTION_PAST } from "@/lib/instance-action-copy";
import { LXDInstanceStatus, useTerminalStore } from "@/lib/terminal-store";
import { toast } from "@/hooks/use-toast";
import { useTenantAccess } from "@/hooks/use-tenant-access";
import {
  isActorScopeChangedError,
  useInstancePowerAction,
} from "@/hooks/use-instance-power-action";

interface InstanceOperationsProps {
  terminalId: string;
  instanceName: string;
  host: string;
  project: string;
  instanceStatus: LXDInstanceStatus;
}

type OperationType = 'start' | 'stop' | 'restart';

interface ConfirmDialogState {
  open: boolean;
  operation: OperationType | null;
  title: string;
  description: string;
}


export function InstanceOperations({
  terminalId,
  instanceName,
  host,
  project,
  instanceStatus,
}: InstanceOperationsProps) {
  const updateInstanceStatus = useTerminalStore(s => s.updateInstanceStatus);
  const updateTerminalStatus = useTerminalStore(s => s.updateTerminalStatus);
  const executePowerAction = useInstancePowerAction();
  // The same rule as the console toolbar: a Tenant whose grant does not cover power, or whose paid
  // term is read-only, sees the controls disabled with the reason instead of a refusal afterwards.
  const { hasPermission, termReadOnlyReason } = useTenantAccess();
  const canOperate = hasPermission(host, project, instanceName, "operate");
  const deniedReason =
    termReadOnlyReason(host, project, instanceName) ?? "You do not have permission to change this instance's power state";
  
  const [loading, setLoading] = useState<OperationType | null>(null);
  const [confirmDialog, setConfirmDialog] = useState<ConfirmDialogState>({
    open: false,
    operation: null,
    title: "",
    description: "",
  });

  const executeOperation = useCallback(async (operation: OperationType) => {
    setLoading(operation);
    
    const transitionStatus: Record<OperationType, LXDInstanceStatus> = {
      start: 'Starting',
      stop: 'Stopping',
      restart: 'Restarting',
    };
    updateInstanceStatus(terminalId, transitionStatus[operation]);

    try {
      const result = await executePowerAction(operation, {
        name: instanceName,
        host,
        project,
        force: false,
        timeout: 30,
      });
      
      // new_status may arrive lowercase or capitalised, ex; "running" or "Running".
      let newStatus: LXDInstanceStatus;
      if (result.new_status) {
        const statusMap: Record<string, LXDInstanceStatus> = {
          'running': 'Running',
          'stopped': 'Stopped',
          'frozen': 'Frozen',
          'error': 'Error',
          'Running': 'Running',
          'Stopped': 'Stopped',
          'Frozen': 'Frozen',
          'Error': 'Error',
        };
        newStatus = statusMap[result.new_status] || 'Unknown';
      } else {
        // No new_status in the response: infer it from the operation.
        newStatus = operation === 'start' ? 'Running' :
                   operation === 'stop' ? 'Stopped' :
                   'Running'; // restart ends in Running
      }
      
      updateInstanceStatus(terminalId, newStatus);
      
      // A stopped instance ends the terminal connection.
      if (operation === 'stop') {
        updateTerminalStatus(terminalId, 'disconnected');
      }
      
      toast({
        title: `Instance ${POWER_ACTION_PAST[operation]}`,
        description: `${instanceName} is now ${newStatus.toLowerCase()}.`,
      });
      
    } catch (error) {
      if (isActorScopeChangedError(error)) return;
      console.error(`Failed to ${operation} instance:`, error);
      updateInstanceStatus(terminalId, 'Error');
      toast({
        title: `Could not ${operation} instance`,
        description: error instanceof Error ? error.message : 'Unknown error occurred.',
        variant: 'destructive',
      });
    } finally {
      setLoading(null);
    }
  }, [executePowerAction, host, instanceName, project, terminalId, updateInstanceStatus, updateTerminalStatus]);

  // Stop and restart ask for confirmation first.
  const requestOperation = useCallback((operation: OperationType) => {
    if (operation === 'start') {
      executeOperation(operation);
      return;
    }

    const dialogConfig: Record<OperationType, { title: string; description: string }> = {
      start: { title: '', description: '' },
      stop: {
        title: `Stop ${instanceName}?`,
        description: `This will gracefully stop the instance. The terminal connection will be lost. You can start it again later.`,
      },
      restart: {
        title: `Restart ${instanceName}?`,
        description: `This will restart the instance. The terminal connection will be temporarily lost and will attempt to reconnect after restart.`,
      },
    };

    setConfirmDialog({
      open: true,
      operation,
      ...dialogConfig[operation],
    });
  }, [instanceName, executeOperation]);

  const handleConfirm = useCallback(() => {
    if (confirmDialog.operation) {
      executeOperation(confirmDialog.operation);
    }
    setConfirmDialog(prev => ({ ...prev, open: false }));
  }, [confirmDialog.operation, executeOperation]);

  const isRunning = instanceStatus === 'Running';
  const isStopped = instanceStatus === 'Stopped';
  const isTransitioning = ['Starting', 'Stopping', 'Restarting'].includes(instanceStatus);
  const isUnknownOrError = ['Unknown', 'Error'].includes(instanceStatus);
  
  // Unknown or Error shows every control, because the real state is uncertain.
  const showStart = isStopped || isUnknownOrError;
  const showRestartStop = isRunning || isUnknownOrError;
  
  const isDisabled = isTransitioning || loading !== null || !canOperate;
  const tip = (allowed: string) => (canOperate ? allowed : deniedReason);

  return (
    <TooltipProvider delayDuration={100}>
      <div 
        className="flex items-center gap-0.5 mr-1 border-r border-gray-600 pr-1 touch-manipulation"
        onClick={(e) => e.stopPropagation()}
        onMouseDown={(e) => e.stopPropagation()}
        onTouchStart={(e) => e.stopPropagation()}
        onTouchEnd={(e) => e.stopPropagation()}
        onPointerDown={(e) => e.stopPropagation()}
      >
        {showStart && (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                className={cn(
                  "h-8 w-8 min-h-[32px] min-w-[32px] terminal-status text-gray-400 hover:text-status-online hover:bg-terminal-raised touch-manipulation active:scale-95",
                  loading === 'start' && "text-status-online"
                )}
                onClick={() => requestOperation('start')}
                onTouchEnd={(e) => { e.preventDefault(); if (!isDisabled) requestOperation('start'); }}
                disabled={isDisabled}
                aria-label={tip("Start Instance")}
              >
                {loading === 'start' ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Play className="h-4 w-4" />
                )}
              </Button>
            </TooltipTrigger>
            <TooltipContent>{tip("Start Instance")}</TooltipContent>
          </Tooltip>
        )}

        {showRestartStop && (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                className={cn(
                  "h-8 w-8 min-h-[32px] min-w-[32px] text-gray-400 hover:text-gray-100 hover:bg-terminal-raised touch-manipulation active:scale-95",
                  loading === 'restart' && "text-gray-100"
                )}
                onClick={() => requestOperation('restart')}
                onTouchEnd={(e) => { e.preventDefault(); if (!isDisabled) requestOperation('restart'); }}
                disabled={isDisabled}
                aria-label={tip("Restart Instance")}
              >
                {loading === 'restart' ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <RotateCcw className="h-4 w-4" />
                )}
              </Button>
            </TooltipTrigger>
            <TooltipContent>{tip("Restart Instance")}</TooltipContent>
          </Tooltip>
        )}

        {showRestartStop && (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                className={cn(
                  "h-8 w-8 min-h-[32px] min-w-[32px] terminal-status text-gray-400 hover:text-status-offline hover:bg-terminal-raised touch-manipulation active:scale-95",
                  loading === 'stop' && "text-status-offline"
                )}
                onClick={() => requestOperation('stop')}
                onTouchEnd={(e) => { e.preventDefault(); if (!isDisabled) requestOperation('stop'); }}
                disabled={isDisabled}
                aria-label={tip("Stop Instance")}
              >
                {loading === 'stop' ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Square className="h-4 w-4" />
                )}
              </Button>
            </TooltipTrigger>
            <TooltipContent>{tip("Stop Instance")}</TooltipContent>
          </Tooltip>
        )}

        {isTransitioning && !loading && (
          <Tooltip>
            <TooltipTrigger asChild>
              <div className="h-8 w-8 min-h-[32px] min-w-[32px] flex items-center justify-center">
                <Loader2 className="terminal-status h-4 w-4 animate-spin text-status-pending" />
              </div>
            </TooltipTrigger>
            <TooltipContent>{instanceStatus}…</TooltipContent>
          </Tooltip>
        )}
      </div>

      <AlertDialog open={confirmDialog.open} onOpenChange={(open) => setConfirmDialog(prev => ({ ...prev, open }))}>
        <AlertDialogContent className="bg-terminal border-terminal-border">
          <AlertDialogHeader>
            <AlertDialogTitle className="text-gray-100">
              {confirmDialog.title}
            </AlertDialogTitle>
            <AlertDialogDescription className="text-gray-400">
              {confirmDialog.description}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel className="bg-gray-700 text-gray-200 hover:bg-gray-600 border-gray-600">
              Cancel
            </AlertDialogCancel>
            <AlertDialogAction
              onClick={handleConfirm}
              className={cn(
                confirmDialog.operation === 'stop' && "bg-destructive text-destructive-foreground hover:bg-destructive/90"
              )}
            >
              {confirmDialog.operation === 'stop' ? 'Stop Instance' : 'Restart Instance'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </TooltipProvider>
  );
}

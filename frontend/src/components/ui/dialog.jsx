import * as Dialog from '@radix-ui/react-dialog'
import { X } from 'lucide-react'
import { cn } from '../../lib/utils'
export const Modal = Dialog.Root
export const Trigger = Dialog.Trigger
export function Content({ title, description, children, className }) {
  return (
    <Dialog.Portal>
      <Dialog.Overlay className="fixed inset-0 z-40 bg-black/60 backdrop-blur-sm" />
      <Dialog.Content className={cn('modal', className)}>
        <Dialog.Title className="text-2xl font-semibold tracking-tight">
          {title}
        </Dialog.Title>
        <Dialog.Description className="mt-3 mb-6 opacity-80">
          {description}
        </Dialog.Description>
        {children}
        <Dialog.Close className="absolute top-4 right-4 p-2" aria-label="Close">
          <X size={20} />
        </Dialog.Close>
      </Dialog.Content>
    </Dialog.Portal>
  )
}

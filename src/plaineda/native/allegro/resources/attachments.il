; Observe foreign attachment metadata and retain file materializations before exit.
; None of these attachments is created, changed or deleted by this program.
(defun pedaAttachmentData (value)
  (cond
    ((null value) nil)
    ((eq value t) t)
    ((stringp value) value)
    ((numberp value) value)
    ((symbolp value) (get_pname value))
    ((listp value) (foreach mapcar item value (pedaAttachmentData item)))
    (t (error "UNSUPPORTED_ATTACHMENT_METADATA"))))
(setq pedaAttachmentPort (outfile "attachments.sexp"))
(fprintf pedaAttachmentPort "(%L\n" "plaineda/attachment-observation/2")
(setq pedaAttachmentIndex 0)
(foreach name (axlGetAllAttachmentNames)
  (let ((meta (axlGetAttachment name))
        (file (axlGetAttachment name 'file))
        (destination (sprintf nil "attachment-%04d.bin" pedaAttachmentIndex)))
    (unless meta (error "ATTACHMENT_METADATA_MISSING"))
    (if (and file file->data)
      (unless (axlOSFileCopy file->data destination nil) (error "ATTACHMENT_COPY_FAILED"))
      (setq destination nil))
    (fprintf pedaAttachmentPort "%L\n"
      (pedaAttachmentData
        (list name destination
          (foreach mapcar field meta->?
            (list (get_pname field) (if (eq field 'data) nil (get meta field)))))))
    (setq pedaAttachmentIndex (add1 pedaAttachmentIndex))))
(fprintf pedaAttachmentPort "%L)\n" (list "complete" t))
(close pedaAttachmentPort)

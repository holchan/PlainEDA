; Capture public baseline records before diagnostic ownership consultation.
; No save or source-file mutation belongs here; diagnostics use the unsaved copy.
(defun pedaData (value)
  (cond
    ((null value) nil)
    ((eq value t) t)
    ((stringp value) value)
    ((eq (type value) 'flonum) (list "decimal" (sprintf nil "%.17g" value)))
    ((numberp value) value)
    ((symbolp value) (get_pname value))
    ((listp value) (foreach mapcar item value (pedaData item)))
    (t (list "foreign" (sprintf nil "%L" value)))))

(defun pedaRecord (tag values)
  (fprintf pedaObservation "%L\n" (cons tag (pedaData values))))

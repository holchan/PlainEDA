; Match actual public arc facts exactly. Local construction changes no source values.
(defun pedaExactArcKey (center start end clockwise closed format)
  (let ((a (sprintf nil format (float (car start)) (float (cadr start))))
        (b (sprintf nil format (float (car end)) (float (cadr end)))) (swap nil))
    (when (and closed (alphalessp b a))
      (setq swap a)
      (setq a b)
      (setq b swap)
      (setq clockwise (not clockwise)))
    (sprintf nil "%L" (list
      (sprintf nil "%.17g,%.17g" (float (car center)) (float (cadr center))) a b
      (if clockwise "cw" "ccw")))))

(defun pedaExactArcKeys (object closed format)
  (cond
    ((null object) nil)
    ((and (equal object->objType "arc") (not object->isCircle))
      (list (pedaExactArcKey object->xy (car object->startEnd)
        (cadr object->startEnd) object->isClockwise closed format)))
    ((member 'segments object->?)
      (let ((result nil))
        (foreach child object->segments
          (foreach key (pedaExactArcKeys child closed format)
            (setq result (cons key result))))
        result))
    (t nil)))

(defun pedaExactArcsMatch (object wanted closed format)
  (let ((actual (pedaExactArcKeys object closed format))
        (counts (makeTable "plaineda_arc_counts" 0)) (good t))
    (when (not (equal (length actual) (length wanted))) (setq good nil))
    (foreach key wanted (setarray counts key (plus 1 (arrayref counts key))))
    (foreach key actual
      (setarray counts key (difference (arrayref counts key) 1))
      (when (lessp (arrayref counts key) 0) (setq good nil)))
    good))

(defun pedaExactArcOriginFits (bounds extents origin)
  (and
    (geqp (difference (caar bounds) (car origin)) (caar extents))
    (geqp (difference (cadar bounds) (cadr origin)) (cadar extents))
    (leqp (difference (caadr bounds) (car origin)) (caadr extents))
    (leqp (difference (cadadr bounds) (cadr origin)) (cadadr extents))))

; A public constructor can recompute the centre from rounded endpoints.
; Select inputs by the independently observed target, never by a tolerance.
(defun pedaExactArcInput (center start end clockwise layer candidates format)
  (let ((wanted (list (pedaExactArcKey center start end clockwise nil format)))
        (selected nil) (path nil) (created nil) (object nil))
    (foreach candidate candidates
      (unless selected
        (setq path (axlPathStart (list start) 0.0))
        (unless (and path (axlPathArcCenter path nil end clockwise candidate))
          (error "ARC_INPUT_PATH_FAILED"))
        (setq created (axlDBCreatePath path layer 'line nil))
        (setq object (car (car created)))
        (unless object (error "ARC_INPUT_CREATE_FAILED"))
        (when (pedaExactArcsMatch object wanted nil format) (setq selected candidate))
        (unless (axlDeleteObject object) (error "ARC_INPUT_DELETE_FAILED"))))
    selected))

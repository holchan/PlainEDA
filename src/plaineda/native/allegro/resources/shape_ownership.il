; Diagnostic consultation in an unsaved Runtime-owned copy, after baseline capture.
; Ordinary DPL snapshots prevent inherited links from following later mutations.
(defun pedaShapeSnapshot (p)
  (cons nil (foreach mapcar value p->??
    (if (listp value) (copy value) value))))

(defun pedaShapeParam (name)
  (axlGetParam (strcat "shapeDynamic:etch/shapeDynamicLayer:" name)))

(defun pedaShapeGroup (name conductors)
  (let ((layer (car (setof item conductors (equal item->name name)))))
    (unless layer (error "SHAPE_PHYSICAL_SCOPE_MISSING"))
    (cond
      ((or (equal name (car conductors)->name)
           (equal name (car (last conductors))->name)) "cdn_outer")
      ((equal layer->layerType "PLANE") "cdn_inner_plane")
      ((equal layer->layerType "CONDUCTOR") "cdn_inner_signal")
      (t (error "SHAPE_PHYSICAL_SCOPE_UNCLASSIFIED")))))

(defun pedaShapeKey (name field)
  (strcat name "/" (get_pname field)))

(defun pedaShapeCheckOriginal (snapshot actual)
  (foreach key snapshot->?
    (unless (and (member key actual->?) (equal (get snapshot key) (get actual key)))
      (error "SHAPE_DIAGNOSTIC_CHANGED_ORIGINAL_VALUES"))))

(defun pedaObserveShapeOwnership ()
  (let ((baseline (makeTable "plaineda_shape_baseline" nil))
        (owners (makeTable "plaineda_shape_owners" nil))
        (witnesses (makeTable "plaineda_shape_witnesses" nil))
        (conductors (setof layer (axlXSectionGet nil 'all) layer->conductor))
        (groups (makeTable "plaineda_shape_groups" nil))
        (global (axlGetParam "shapeDynamic"))
        (q (1.0 / (axlGetParam "paramDesign")->DBUperUU))
        (active nil) (result nil))
    (foreach name pedaShapeScopes
      (setarray baseline name (pedaShapeSnapshot (pedaShapeParam name))))
    (foreach name '("cdn_outer" "cdn_inner_plane" "cdn_inner_signal")
      (when ((length (arrayref baseline name)->?) > 1) (setq active t)))
    (when active
      (unless conductors (error "SHAPE_PHYSICAL_SCOPE_MISSING"))
      (foreach name (nthcdr 3 pedaShapeScopes)
        (setarray groups name (pedaShapeGroup name conductors)))
      (foreach group '("cdn_outer" "cdn_inner_plane" "cdn_inner_signal")
        (let ((authored (arrayref baseline group))
              (members (setof name (nthcdr 3 pedaShapeScopes)
                         (equal (arrayref groups name) group)))
              (pending nil) (working nil))
          (foreach name members
            (let ((child (arrayref baseline name)))
              (foreach field pedaShapeFields
                (let ((key (pedaShapeKey name field)))
                  (cond
                    ((not (member field child->?)) (setarray owners key "ABSENT"))
                    ((or (not (member field authored->?))
                         (not (equal (get child field) (get authored field))))
                      (setarray owners key "LOCAL"))
                    (t (setq pending t)))))))
          (when pending
            ; Materialize companions only in the diagnostic copy. Its original
            ; group presence stays in the baseline parameter records.
            (setq pedaShapeWorking (pedaShapeParam group))
            PLAINEDA_SHAPE_MATERIALIZE
            (unless (axlSetParam pedaShapeWorking) (error "SHAPE_DIAGNOSTIC_HELPER_FAILED"))
            (setq working (pedaShapeSnapshot (pedaShapeParam group)))
            (pedaShapeCheckOriginal authored working)
            (foreach name members
              (pedaShapeCheckOriginal (arrayref baseline name) (pedaShapeParam name)))
            (foreach field pedaShapeFields
              (when (member field authored->?)
                (let ((old (get authored field)) (targets nil))
                  (setq targets (setof name members
                        (let ((child (arrayref baseline name)))
                          (and (member field child->?) (equal (get child field) old)))))
                  (when targets
                    (foreach marker (pedaShapeMarkers field working q)
                      (setq marker (pedaShapeGridMarker field marker))
                      (unless (equal marker old)
                        (setq pedaShapeWorking (pedaShapeParam group))
                        (pedaShapePrepareMarker pedaShapeWorking field marker q)
                        (pedaShapeSetMarker pedaShapeWorking field marker)
                        (unless (axlSetParam pedaShapeWorking)
                          (error "SHAPE_DIAGNOSTIC_MARKER_FAILED"))
                        (let ((parent (get (pedaShapeParam group) field)))
                          (unless (equal parent marker)
                            (error "SHAPE_DIAGNOSTIC_MARKER_IGNORED: %L %L %L %L"
                              group field marker parent))
                          (foreach name targets
                            (let ((actual (get (pedaShapeParam name) field))
                                  (key (pedaShapeKey name field)) (verdict nil))
                              (setq verdict (cond ((equal actual old) "LOCAL")
                                                  ((equal actual marker) "INHERITED")
                                                  (t (error "SHAPE_DIAGNOSTIC_AMBIGUOUS"))))
                              (when (and (arrayref owners key)
                                         (not (equal (arrayref owners key) verdict)))
                                (error "SHAPE_DIAGNOSTIC_NONCONVERGENT"))
                              (setarray owners key verdict)
                              (setarray witnesses key (cons (list marker parent actual)
                                (arrayref witnesses key))))))
                        (setq pedaShapeWorking (pedaShapeParam group))
                        PLAINEDA_SHAPE_RESTORE
                        (unless (axlSetParam pedaShapeWorking)
                          (error "SHAPE_DIAGNOSTIC_RESTORE_FAILED"))
                        (unless (equal working->?? (pedaShapeParam group)->??)
                          (error "SHAPE_DIAGNOSTIC_RESTORE_MISMATCH"))
                        (foreach name members
                          (pedaShapeCheckOriginal (arrayref baseline name) (pedaShapeParam name))))))))))
          (foreach name members
            (setq result (cons (list name group
              (foreach mapcar field pedaShapeFields
                (let ((key (pedaShapeKey name field)))
                  (unless (arrayref owners key) (error "SHAPE_DIAGNOSTIC_INCOMPLETE"))
                  (list field (arrayref owners key) (reverse (arrayref witnesses key)))))) result)))))
      (reverse result))))

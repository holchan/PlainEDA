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

(defun pedaObject (object)
  (when object
    (let ((key (sprintf nil "%L" object)) (attributes object->?) (value nil))
      (unless (arrayref pedaObserved key)
        (setarray pedaObserved key t)
        (setq value (if (and (member 'prop attributes) object->prop)
            (axlDBGetProperties object) nil))
        (foreach property value
          (unless (member (car property) pedaRequiredProperties)
            (setq pedaRequiredProperties (cons (car property) pedaRequiredProperties))))
        (pedaRecord "object" (list key object->?? value))
        (when (equal object->objType "pin")
          (let ((texts (axlDBGetAttachedText object)))
            (setq pedaPinText (cons (list object texts) pedaPinText))
            (foreach text texts (pedaObject text))))
        (when (member 'pads attributes)
          (foreach pad object->pads (pedaPad pad))
          (when (equal object->objType "via")
            (pedaRecord "inventory" (list (strcat "via-pad-geometry:" key)
              (foreach mapcar pad object->pads
                (list pad
                  (foreach mapcar path pad->figure
                    (list path (list (axlPathGetWidth path)
                      (foreach mapcar seg (axlPathGetPathSegs path)
                        (list (axlPathSegGetEndPoint seg) (axlPathSegGetArcCenter seg)
                          (axlPathSegGetArcClockwise seg) (axlPathSegGetWidth seg))))))))))))
        (foreach field '(net branch definition autoObject)
          (when (member field attributes) (pedaObject (get object field))))
        (foreach field '(children segments voids pins padstacks symdefs symbols nets branches ecsets groups components compdefs parentGroups groupMembers)
          (when (member field attributes)
            (setq value (get object field))
            (foreach child value (pedaObject child))))
        (when (member 'parent attributes) (pedaObject object->parent))))))

(defun pedaPad (pad)
  (let ((key (sprintf nil "%L" pad)))
    (unless (arrayref pedaObserved key)
      (setarray pedaObserved key t)
      (pedaRecord "object" (list key pad->?? nil))
      (when (or (member pad->figureName '("SHAPE" "FLASH" "OBLONG_X"))
                (and (equal pad->type "KEEPOUT") (not (equal pad->figureName "NULL"))))
        (pedaRecord "inventory" (list (strcat "pad-outline:" key)
          (foreach mapcar path pad->figure
            (list (axlPathGetWidth path)
              (foreach mapcar seg (axlPathGetPathSegs path)
                (list (axlPathSegGetEndPoint seg) (axlPathSegGetArcCenter seg)
                  (axlPathSegGetArcClockwise seg) (axlPathSegGetWidth seg)))))))))))

(defun pedaParameter (name)
  (unless (member name pedaParameters)
    (setq pedaParameters (cons name pedaParameters))
    (let ((parameter (axlGetParam name)))
      (pedaRecord "parameter" (list name (if parameter parameter->?? nil)))
      (when (rexMatchp "^paramTextBlock:" name)
        (pedaRecord "inventory" (list (strcat "text-block-name:" name)
          (axlDBTextBlockGetName (atoi (cadr (parseString name ":")))))))
      (when (and parameter (member 'groupMembers parameter->?))
        (foreach child parameter->groupMembers
          (cond
            ((equal name "paramTextGroup")
              (pedaParameter (strcat "paramTextBlock:" child)))
            ((equal name "paramLayerGroup")
              (pedaParameter (strcat "paramLayerGroup:" child)))
            ((rexMatchp "^paramLayerGroup:" name)
              (pedaParameter (strcat name "/paramLayer:" child)))
            ((equal name "artwork")
              (pedaParameter (strcat "artwork:" child)))))))))

(defun pedaPadQueries (padstack)
  (let ((layers (append
          (foreach mapcar layer (axlSubclasses "ETCH") (strcat "ETCH/" layer))
          (append '("PIN/SOLDERMASK_TOP" "PIN/SOLDERMASK_BOTTOM"
            "PIN/PASTEMASK_TOP" "PIN/PASTEMASK_BOTTOM"
            "PIN/FILMMASKTOP" "PIN/FILMMASKBOTTOM"
            "COVERLAY_TOP" "COVERLAY_BOTTOM"
            internal adjacent backdrillStart backdrillClearance backdrillSoldermask)
          (foreach mapcar layer (axlPadUserMaskLayers) (strcat "PIN/" layer)))))
        (result nil))
    (foreach layer layers
      (foreach category '("REGULAR" "ANTI" "THERMAL" "KEEPOUT")
        (let ((pad (axlDBGetPad padstack layer category)))
          (when pad (pedaPad pad))
          (setq result (cons (list layer category pad) result)))))
    (reverse result)))

(setq pedaObservation (outfile "observation.sexp"))
(fprintf pedaObservation "(\"plaineda/allegro-observation/1\"\n")
(pedaRecord "inventory" (list "via_geometry_version" 2))
(setq pedaObserved (makeTable "plaineda_observed" nil))
(setq pedaParameters nil)
(setq pedaPinText nil)
(pedaRecord "type" (list (axlDesignType nil) (axlDesignType t)))
(pedaRecord "root" (list (sprintf nil "%L" (axlDBGetDesign))))
(pedaObject (axlDBGetDesign))
(pedaRecord "inventory" (list "pad_queries"
  (foreach mapcar padstack (axlDBGetDesign)->padstacks
    (list padstack (pedaPadQueries padstack)))))
(setq pedaPinKeepouts nil)
(setq pedaPhysicalPins (axlDBGetDesign)->pins)
(foreach symbol (axlDBGetDesign)->symbols
  (setq pedaPhysicalPins (append pedaPhysicalPins symbol->pins)))
(foreach pin pedaPhysicalPins
  (foreach layer (axlSubclasses "ETCH")
    (let ((pad (axlDBGetPad pin (strcat "ETCH/" layer) "KEEPOUT")))
      (when (and pad (not (equal pad->figureName "NULL")))
        (pedaPad pad)
        (setq pedaPinKeepouts (cons (list pin layer pad) pedaPinKeepouts))))))
(pedaRecord "inventory" (list "pin_keepouts" (reverse pedaPinKeepouts)))
(foreach object (axlDBGetDesign)->text (pedaObject object))
(foreach name (axlGetParam nil) (pedaParameter name))
(setq pedaShapeScopes (append '("cdn_outer" "cdn_inner_plane" "cdn_inner_signal")
                             (axlSubclasses "ETCH")))
(pedaRecord "inventory" (list "dynamic_shape_scopes" pedaShapeScopes))
(foreach name pedaShapeScopes
  (pedaParameter (strcat "shapeDynamic:etch/shapeDynamicLayer:" name)))
(pedaRecord "inventory" (list "layers"
  (foreach mapcar class (axlClasses)
    (list class (axlSubclasses class)
      (axlSubclasses class ?field 'userDefined)))))
(pedaRecord "inventory" (list "layer_palette"
  (list (axlColorGet 'background) (axlColorGet 'all)
        (axlColorGet 'count) (axlColorGet 'pattern))))
(pedaRecord "inventory" (list "xsection"
  (foreach mapcar layer (axlXSectionGet nil 'all) layer->??)))
(foreach layer (axlXSectionGet nil 'all) (pedaObject layer))
(pedaRecord "inventory" (list "xsection_objects" (axlXSectionGet nil 'all)))
(pedaRecord "inventory" (list "xsection_locks" (axlXSectionGet nil 'locked)))
(pedaRecord "inventory" (list "user_masks" (axlPadUserMaskLayers)))
(pedaRecord "inventory" (list "grids"
  (foreach mapcar name (axlDBGridGet nil) (list name (axlDBGridGet name)))))
(pedaRecord "inventory" (list "attachments" (axlGetAllAttachmentNames)))
(pedaRecord "inventory" (list "step_mappings"
  (list (axlStepGet 'map nil nil) (axlStepGet nil 'primary nil) (axlStepGet nil 'alt nil))))
(pedaRecord "inventory" (list "symdef_step_mappings"
  (foreach mapcar definition (axlDBGetDesign)->symdefs
    (list definition
      (list (axlStepGet 'map nil definition)
            (axlStepGet nil 'primary definition) (axlStepGet nil 'alt definition))))))
(pedaRecord "inventory" (list "material_library"
  (let ((attachment (axlGetAttachment "CMFDBAttachment" 'string)))
    (if attachment attachment->data nil))))
(pedaRecord "inventory" (list "plaineda_state"
  (let ((attachment (axlGetAttachment "PLAINEDA_STATE_V1" 'string)))
    (if attachment attachment->data nil))))
(pedaRecord "inventory" (list "plaineda_state_parts"
  (let ((parts nil) (total 0) (attachment nil) (payload nil))
    (foreach name (axlGetAllAttachmentNames)
      (when (rexMatchp "^PLAINEDA_STATE_V1_" name)
        (when (geqp (length parts) pedaStatePartsMax)
          (error "STATE_PART_COUNT_EXCEEDED"))
        (setq attachment (axlGetAttachment name 'string))
        (setq payload (and attachment attachment->data))
        (unless (stringp payload) (error "STATE_PART_UNREADABLE"))
        (setq total (plus total (strlen payload)))
        (when (greaterp total pedaStateTransportMax)
          (error "STATE_TRANSPORT_SIZE_EXCEEDED"))
        (setq parts (cons (list name payload) parts))))
    (reverse parts))))
(pedaRecord "inventory" (list "exact_curves"
  (let ((attachment (axlGetAttachment "PLAINEDA_EXACT_CURVES_V1" 'string)))
    (if attachment attachment->data nil))))
(pedaRecord "inventory" (list "text_styles" (axlDBGetTextStyle nil)))
(pedaRecord "inventory" (list "text_style_owners"
  (foreach mapcar styleName (axlDBGetTextStyle nil)
    (let ((style (axlDBGetTextStyle styleName)))
      (unless style (error "TEXT_STYLE_OWNER_MISSING"))
      (list styleName style (axlDBGetTextStyleCharacteristics style))))))
(pedaRecord "inventory" (list "electrical_constraints"
  (foreach mapcar cset (axlDBGetDesign)->ecsets
    (list cset cset->name (axlCNSIsCsetLocked 'electrical cset->name)
      (axlCNSEcsetValueGet cset 'all nil)))))
(pedaRecord "inventory" (list "electrical_constraint_modes" (axlCNSEcsetModeGet 'all)))
(pedaRecord "inventory" (list "generic_constraints"
  (foreach mapcar family '(physical spacing sameNet)
    (list family
      (foreach mapcar name (axlCnsList family)
        (list name (axlCNSIsCsetLocked family name)
          (foreach mapcar layer (axlSubclasses "ETCH")
            (list layer
              (cond
                ((eq family 'physical) (axlCNSGetPhysical name layer nil))
                ((eq family 'spacing) (axlCNSGetSpacing name layer nil))
                ((eq family 'sameNet) (axlCNSGetSameNet name layer nil)))))))))))
(pedaRecord "inventory" (list "generic_constraint_modes"
  (list (list "Physical" (axlCNSPhysicalModeGet 'all))
        (list "Spacing" (axlCNSSpacingModeGet 'all))
        (list "SameNet" (axlCNSSameNetModeGet 'all)))))
(pedaRecord "inventory" (list "generic_cset_names" (axlCnsList 'genericCset)))
(foreach object (axlDBGetShapes nil) (pedaObject object))

; The selection API enumerates non-shape free artwork. Visibility changes remain
; in this disposable observation session; persisted display was observed above.
(axlDBRefreshId nil)
(axlVisibleDesign t)
(axlClearSelSet)
(axlSetFindFilter ?enabled (list "noall" "alltypes" "invisible") ?onButtons (list "alltypes"))
(axlAddSelectAll)
(pedaRecord "selected" (list (axlGetSelSet)))
(foreach object (axlGetSelSet) (pedaObject object))
(axlClearSelSet)
(pedaRecord "inventory" (list "pin_text" (reverse pedaPinText)))
(pedaRecord "inventory" (list "property_visibility" (axlDBGetPropDict nil)))
(setq pedaUserProperties (axlDBGetPropDict 'user))
(pedaRecord "inventory" (list "property_user" pedaUserProperties))
(foreach name pedaUserProperties
  (unless (member name pedaRequiredProperties)
    (setq pedaRequiredProperties (cons name pedaRequiredProperties))))
(setq pedaPropertyNames (makeTable "plaineda_property_names" nil))
(setq pedaDefinitions nil)
(foreach name pedaRequiredProperties
  (unless (arrayref pedaPropertyNames (upperCase name))
    (setarray pedaPropertyNames (upperCase name) t)
    (let ((definition (axlDBGetPropDictEntry name)))
      (unless definition (error "PROPERTY_DICTIONARY_UNAVAILABLE"))
      (setq pedaDefinitions (cons definition->?? pedaDefinitions)))))
(pedaRecord "inventory" (list "property_definitions" (reverse pedaDefinitions)))
(pedaRecord "complete" (list t))
(fprintf pedaObservation ")\n")
(close pedaObservation)
